"""Commerce services backed entirely by database catalog and profile records.

Every price, availability flag, ETA, dietary rule and allergen check is computed
from persisted rows. Tool/LLM arguments never supply prices, addresses or
catalog records.
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
import secrets
from datetime import timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session, selectinload

from backend.app.config import settings
from backend.app.constants import (
    CANCELLABLE_STATUSES,
    DATASET_ALLERGENS,
    DIET_RANK,
    MAX_SEARCH_LIMIT,
    ORDER_STATUSES,
    ORDER_STATUS_LABELS,
)
from backend.app.errors import AppError
from backend.app.models import (
    Cart,
    CartItem,
    Confirmation,
    Dish,
    Order,
    OrderEvent,
    OrderItem,
    Restaurant,
    User,
)
from backend.app.schemas import (
    AddToCartInput,
    CancelOrderInput,
    GetMenuInput,
    PlaceOrderInput,
    PreviewOrderInput,
    SearchRestaurantsInput,
    TrackOrderInput,
    ViewCartInput,
)
from backend.app.services.guardrails import (
    assert_dish_safe,
    dish_blockers,
    normalize_allergens,
    normalize_city,
    normalize_diet,
)
from backend.app.services.profiles import invalidate_active_confirmations
from backend.app.simulator.engine import advance_order
from backend.app.utils import (
    haversine_km,
    iso,
    json_dumps,
    new_id,
    new_order_id,
    utcnow,
)

# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _normalize_code(raw: Any) -> str:
    return str(raw or "").strip().upper()


def _strict_int(value: Any, field: str, *, code: str = "INVALID_REQUEST") -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise AppError(code, f"{field} must be an integer")
    return value


def _number(value: Any, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise AppError("INVALID_REQUEST", f"{field} must be a number")
    value = float(value)
    if value != value or value in {float("inf"), float("-inf")}:
        raise AppError("INVALID_REQUEST", f"{field} must be finite")
    return value


def _tokens_match(query: str, text: str) -> bool:
    """All query tokens must appear in text, accepting simple plural forms."""
    q_tokens = [t for t in re.split(r"[^a-z0-9]+", query.lower()) if t]
    haystack = text.lower()
    for token in q_tokens:
        if token in haystack:
            continue
        if len(token) > 3 and token.endswith("s") and token[:-1] in haystack:
            continue
        if (token + "s") in haystack:
            continue
        return False
    return True


def _request_extra_diet(args: SearchRestaurantsInput | AddToCartInput) -> str | None:
    requested: list[str] = []
    if getattr(args, "diet", None) is not None:
        requested.append(normalize_diet(args.diet, error_code="INVALID_REQUEST"))
    if getattr(args, "veg", None) is True:
        requested.append("veg")
    if getattr(args, "jain", None) is True:
        requested.append("jain")
    if not requested:
        return None
    return max(requested, key=lambda d: DIET_RANK.get(d, 0))


def _validate_search_numbers(args: SearchRestaurantsInput) -> None:
    if args.limit < 1 or args.limit > MAX_SEARCH_LIMIT:
        raise AppError("INVALID_REQUEST", f"limit must be between 1 and {MAX_SEARCH_LIMIT}")
    for field in ("max_price", "min_price", "max_total", "max_eta", "max_delivery_minutes", "min_rating"):
        value = getattr(args, field)
        if value is not None and _number(value, field) < 0:
            raise AppError("INVALID_REQUEST", f"{field} must be non-negative")
    if args.min_rating is not None and args.min_rating > 5:
        raise AppError("INVALID_REQUEST", "min_rating cannot exceed 5")
    for field in ("max_spice", "min_spice"):
        value = getattr(args, field)
        if value is not None:
            _strict_int(value, field)
            if not (0 <= value <= 5):
                raise AppError("INVALID_REQUEST", f"{field} must be between 0 and 5")
    if args.min_spice is not None and args.max_spice is not None and args.min_spice > args.max_spice:
        raise AppError("INVALID_REQUEST", "min_spice cannot exceed max_spice")
    if args.max_price is not None and args.min_price is not None and args.min_price > args.max_price:
        raise AppError("INVALID_REQUEST", "min_price cannot exceed max_price")


# ---------------------------------------------------------------------------
# Catalog reads & serialization
# ---------------------------------------------------------------------------


def dish_public(dish: Dish, *, eta_minutes: int | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": dish.id,
        "dish_id": dish.id,
        "restaurant_id": dish.restaurant_id,
        "name": dish.name,
        "veg_type": dish.veg_type,
        "jain_friendly": bool(dish.jain_friendly),
        "spice_level": dish.spice_level,
        "allergens": list(dish.allergens),
        "price": dish.price,
        "prep_minutes": dish.prep_minutes,
        "rating": dish.rating,
    }
    if eta_minutes is not None:
        data["eta_minutes"] = eta_minutes
    return data


def restaurant_public(restaurant: Restaurant, *, user: User | None = None, eta_minutes: int | None = None) -> dict[str, Any]:
    """Public restaurant view. `description` is always the sanitized version."""
    data: dict[str, Any] = {
        "id": restaurant.id,
        "restaurant_id": restaurant.id,
        "name": restaurant.name,
        "city": restaurant.city,
        "cuisine": restaurant.cuisine,
        "description": restaurant.description,
        "rating": restaurant.rating,
        "open_hours": restaurant.open_hours,
        "is_open": bool(restaurant.is_open),
        "price_band": restaurant.price_band,
        "lat": restaurant.lat,
        "lng": restaurant.lng,
    }
    if user is not None:
        data["deliverable_to_user"] = restaurant.city == user.city
        data["delivery_city"] = user.city
    if eta_minutes is not None:
        data["eta_minutes"] = eta_minutes
    return data


def _delivery_distance_km(user: User, restaurant: Restaurant) -> float:
    return haversine_km(float(user.lat), float(user.lng), float(restaurant.lat), float(restaurant.lng))


def delivery_eta_minutes(user: User, restaurant: Restaurant, prep_minutes: int) -> int:
    """ETA = prep_minutes + travel time from restaurant coordinates to profile."""
    distance = _delivery_distance_km(user, restaurant)
    travel = distance * settings.delivery_travel_minutes_per_km
    return int(math.ceil(prep_minutes + travel))


def _load_restaurant_with_dishes(db: Session, restaurant_id: str) -> Restaurant | None:
    return db.scalar(
        select(Restaurant).options(selectinload(Restaurant.dishes)).where(Restaurant.id == restaurant_id)
    )


# ---------------------------------------------------------------------------
# Tool: search_restaurants
# ---------------------------------------------------------------------------


def search_restaurants(db: Session, user: User, args: SearchRestaurantsInput) -> dict[str, Any]:
    _validate_search_numbers(args)

    requested_city: str | None = None
    if args.city:
        requested_city = normalize_city(args.city, error_code="INVALID_REQUEST")

    if requested_city and requested_city != user.city:
        return {
            "restaurants": [],
            "count": 0,
            "delivery_city": user.city,
            "requested_city": requested_city,
            "profile_constraints": {"diet": user.diet, "allergens": sorted(user.allergen_list)},
            "message": (
                f"Search is limited to your delivery city, {user.city}. "
                f"Update your profile city to order from {requested_city}."
            ),
        }

    extra_diet = _request_extra_diet(args)
    raw_excludes: list[str] = []
    raw_excludes.extend(args.exclude_allergens or [])
    raw_excludes.extend(args.allergen_free or [])
    extra_allergens = normalize_allergens(raw_excludes, error_code="INVALID_REQUEST")

    max_eta = args.max_eta if args.max_eta is not None else args.max_delivery_minutes
    cap = None
    for value in (args.max_price, args.max_total):
        if value is not None:
            cap = float(value) if cap is None else min(cap, float(value))
    floor_price = float(args.min_price) if args.min_price is not None else None
    dish_query = (args.dish_query or "").strip()
    text_query = (args.query or "").strip().lower()
    cuisine_filter = (args.cuisine or "").strip().lower()
    restaurant_filter = _normalize_code(args.restaurant_id) if args.restaurant_id else None

    stmt = (
        select(Restaurant)
        .options(selectinload(Restaurant.dishes))
        .where(Restaurant.city == user.city)
        .order_by(Restaurant.id)
    )
    if args.open_only:
        stmt = stmt.where(Restaurant.is_open.is_(True))
    restaurants = db.scalars(stmt).unique().all()

    matches: list[dict[str, Any]] = []
    for restaurant in restaurants:
        if restaurant_filter and restaurant.id != restaurant_filter:
            continue
        if args.open_only and not restaurant.is_open:
            continue
        if args.min_rating is not None and restaurant.rating < float(args.min_rating):
            continue
        if cuisine_filter and restaurant.cuisine.lower() != cuisine_filter:
            continue
        if text_query:
            needle = text_query
            if not any(
                needle in field.lower()
                for field in (restaurant.name, restaurant.cuisine, restaurant.description, restaurant.city)
            ):
                continue

        dish_rows: list[dict[str, Any]] = []
        for dish in restaurant.dishes:
            if dish_query and not _tokens_match(dish_query, dish.name):
                continue
            if cap is not None and dish.price > cap:
                continue
            if floor_price is not None and dish.price < floor_price:
                continue
            if args.min_spice is not None and dish.spice_level < args.min_spice:
                continue
            if args.max_spice is not None and dish.spice_level > args.max_spice:
                continue
            reasons = dish_blockers(
                dish,
                user_diet=user.diet,
                user_allergens=user.allergen_list,
                extra_allergens=extra_allergens,
                extra_diet=extra_diet,
            )
            if reasons:
                continue
            eta = delivery_eta_minutes(user, restaurant, dish.prep_minutes)
            if max_eta is not None and eta > float(max_eta):
                continue
            item = dish_public(dish, eta_minutes=eta)
            item["allowed"] = True
            item["orderable"] = True
            dish_rows.append(item)

        if not dish_rows:
            continue

        sort_by = args.sort_by
        if sort_by == "price":
            dish_rows.sort(key=lambda d: (d["price"], -d["rating"], d["eta_minutes"], d["id"]))
        elif sort_by == "eta":
            dish_rows.sort(key=lambda d: (d["eta_minutes"], -d["rating"], d["price"], d["id"]))
        elif sort_by == "spice":
            dish_rows.sort(key=lambda d: (-d["spice_level"], -d["rating"], d["price"], d["id"]))
        elif sort_by == "relevance" and dish_query:
            phrase = dish_query.lower()
            dish_rows.sort(
                key=lambda d: (
                    0 if phrase in d["name"].lower() else 1,
                    -d["rating"],
                    d["price"],
                    d["id"],
                )
            )
        else:
            dish_rows.sort(key=lambda d: (-d["rating"], d["price"], d["eta_minutes"], d["id"]))

        matching_count = len(dish_rows)
        shown = dish_rows[:5]
        best_eta = min(d["eta_minutes"] for d in dish_rows)
        best_price = min(d["price"] for d in dish_rows)
        summary = restaurant_public(restaurant, user=user, eta_minutes=best_eta)
        summary.update(
            {
                "matching_count": matching_count,
                "lowest_matching_price": best_price,
                "matching_dishes": shown,
                "dishes": shown,
            }
        )
        matches.append(
            {
                "restaurant": summary,
                "dishes": dish_rows,
                "best_eta": best_eta,
                "best_price": best_price,
                "max_spice": max(d["spice_level"] for d in dish_rows),
                "dishes_per_restaurant": 5,
            }
        )

    if args.sort_by == "price":
        matches.sort(key=lambda m: (m["best_price"], -m["restaurant"]["rating"], m["restaurant"]["id"]))
    elif args.sort_by == "eta":
        matches.sort(key=lambda m: (m["best_eta"], -m["restaurant"]["rating"], m["restaurant"]["id"]))
    elif args.sort_by == "spice":
        matches.sort(key=lambda m: (-m["max_spice"], -m["restaurant"]["rating"], m["best_price"]))
    else:
        matches.sort(key=lambda m: (-m["restaurant"]["rating"], m["best_eta"], m["best_price"], m["restaurant"]["id"]))

    restaurants_out = [m["restaurant"] for m in matches[: args.limit]]
    return {
        "restaurants": restaurants_out,
        "count": len(restaurants_out),
        "total_matching_restaurants": len(matches),
        "delivery_city": user.city,
        "requested_city": requested_city or user.city,
        "profile_constraints": {
            "diet": user.diet,
            "allergens": sorted(user.allergen_list),
            "extra_allergens": extra_allergens,
            "extra_diet": extra_diet,
        },
        "filters": {
            "query": args.query,
            "cuisine": args.cuisine,
            "dish_query": args.dish_query,
            "max_dish_price": cap,
            "min_dish_price": floor_price,
            "max_eta": max_eta,
            "min_spice": args.min_spice,
            "max_spice": args.max_spice,
            "min_rating": args.min_rating,
            "restaurant_id": restaurant_filter,
            "open_only": args.open_only,
            "sort_by": args.sort_by,
        },
        "message": (
            f"Found {len(restaurants_out)} open restaurant(s) in {user.city} with safe matching dishes."
            if restaurants_out
            else f"No safe matching dishes were found in {user.city} for those filters."
        ),
    }


# ---------------------------------------------------------------------------
# Tool: get_menu
# ---------------------------------------------------------------------------


def _resolve_restaurant(db: Session, identifier: str | None) -> Restaurant | None:
    if not identifier or not str(identifier).strip():
        return None
    raw = str(identifier).strip()
    if re.fullmatch(r"R\d{3}", raw, flags=re.I):
        restaurant = _load_restaurant_with_dishes(db, raw.upper())
        if restaurant is not None:
            return restaurant
    needle = raw.lower()
    candidates = db.scalars(
        select(Restaurant).options(selectinload(Restaurant.dishes)).where(Restaurant.name.ilike(raw))
    ).unique().all()
    if candidates:
        return candidates[0]
    # Convenience: unique case-insensitive partial name match when unambiguous.
    partial = [
        r
        for r in db.scalars(select(Restaurant).options(selectinload(Restaurant.dishes))).unique().all()
        if needle in r.name.lower()
    ]
    if len(partial) == 1:
        return partial[0]
    return None


def get_menu(db: Session, user: User, args: GetMenuInput) -> dict[str, Any]:
    identifier = args.restaurant_id or args.restaurant_name
    if not identifier:
        raise AppError("INVALID_REQUEST", "restaurant_id is required")
    restaurant = _resolve_restaurant(db, identifier)
    if restaurant is None:
        raise AppError(
            "NOT_FOUND",
            f"Restaurant {identifier!r} was not found in the catalog.",
            details={"restaurant_id": identifier},
        )

    city_ok = restaurant.city == user.city
    distance = _delivery_distance_km(user, restaurant)
    dishes_out: list[dict[str, Any]] = []
    allowed_count = 0
    blocked_count = 0
    for dish in sorted(restaurant.dishes, key=lambda d: d.id):
        reasons = dish_blockers(dish, user_diet=user.diet, user_allergens=user.allergen_list)
        allowed = len(reasons) == 0
        availability_reasons: list[dict[str, str]] = []
        if not restaurant.is_open:
            availability_reasons.append(
                {"code": "RESTAURANT_CLOSED", "message": f"{restaurant.name} is currently closed."}
            )
        if not city_ok:
            availability_reasons.append(
                {
                    "code": "OUTSIDE_DELIVERY_CITY",
                    "message": f"This restaurant is in {restaurant.city}, not your delivery city {user.city}.",
                }
            )
        orderable = allowed and not availability_reasons
        eta = delivery_eta_minutes(user, restaurant, dish.prep_minutes)
        entry = dish_public(dish, eta_minutes=eta)
        entry.update(
            {
                "allowed": allowed,
                "orderable": orderable,
                "blocked_reasons": reasons,
                "availability_reasons": availability_reasons,
            }
        )
        if allowed:
            allowed_count += 1
        else:
            blocked_count += 1
        if args.only_allowed and not orderable:
            continue
        if not args.include_blocked and not allowed:
            continue
        dishes_out.append(entry)

    summary = restaurant_public(restaurant, user=user)
    summary.update(
        {
            "is_open": bool(restaurant.is_open),
            "status": "open" if restaurant.is_open else "closed",
            "distance_km": round(distance, 2),
        }
    )
    return {
        "restaurant": summary,
        "dishes": dishes_out,
        "count": len(dishes_out),
        "catalog_count": len(restaurant.dishes),
        "allowed_count": allowed_count,
        "blocked_count": blocked_count,
        "profile": {"diet": user.diet, "allergens": sorted(user.allergen_list)},
        "message": (
            f"{restaurant.name} has {len(restaurant.dishes)} dishes in the catalog; "
            f"{allowed_count} match your diet and allergen profile."
            + ("" if restaurant.is_open else " The restaurant is currently closed.")
            + ("" if city_ok else f" It is outside your delivery city ({user.city}).")
        ),
    }


# ---------------------------------------------------------------------------
# Cart helpers & tool: view_cart
# ---------------------------------------------------------------------------


def get_or_create_cart(db: Session, user: User) -> Cart:
    cart = db.scalar(select(Cart).where(Cart.user_id == user.id))
    if cart is None:
        cart = Cart(id=new_id("cart"), user_id=user.id, revision=0)
        db.add(cart)
        db.flush()
    return cart


def _cart_restaurant(db: Session, cart: Cart) -> Restaurant | None:
    if cart.restaurant_id:
        restaurant = db.get(Restaurant, cart.restaurant_id)
        if restaurant is not None:
            return restaurant
    for item in cart.items:
        return item.dish.restaurant
    return None


def _empty_cart_snapshot(cart: Cart, user: User) -> dict[str, Any]:
    return {
        "cart_id": cart.id,
        "revision": cart.revision,
        "restaurant_id": None,
        "restaurant": None,
        "items": [],
        "item_count": 0,
        "line_count": 0,
        "subtotal": 0,
        "total": 0,
        "delivery_fee": 0,
        "tax": 0,
        "currency": "INR",
        "eta_minutes": None,
        "delivery_address": user.address,
        "valid": False,
        "is_empty": True,
        "warnings": [],
        "profile": {"diet": user.diet, "allergens": sorted(user.allergen_list)},
    }


def cart_snapshot(db: Session, user: User, cart: Cart | None = None) -> dict[str, Any]:
    cart = cart or get_or_create_cart(db, user)
    if not cart.items:
        return _empty_cart_snapshot(cart, user)

    restaurant = _cart_restaurant(db, cart)
    city_ok = restaurant is not None and restaurant.city == user.city
    distance = _delivery_distance_km(user, restaurant) if restaurant else 0.0
    items_out: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    max_prep = 0
    subtotal = 0
    for item in sorted(cart.items, key=lambda i: i.dish_id):
        dish = item.dish
        line_total = dish.price * item.quantity
        subtotal += line_total
        max_prep = max(max_prep, dish.prep_minutes)
        reasons = dish_blockers(dish, user_diet=user.diet, user_allergens=user.allergen_list)
        availability_reasons: list[dict[str, str]] = []
        if restaurant is not None and not restaurant.is_open:
            availability_reasons.append(
                {"code": "RESTAURANT_CLOSED", "message": f"{restaurant.name} is currently closed."}
            )
        if restaurant is not None and not city_ok:
            availability_reasons.append(
                {
                    "code": "OUTSIDE_DELIVERY_CITY",
                    "message": f"{restaurant.name} is in {restaurant.city}, not your delivery city {user.city}.",
                }
            )
        allowed = len(reasons) == 0
        orderable = allowed and not availability_reasons
        items_out.append(
            {
                "dish_id": dish.id,
                "name": dish.name,
                "quantity": item.quantity,
                "unit_price": dish.price,
                "price": dish.price,
                "line_total": line_total,
                "veg_type": dish.veg_type,
                "jain_friendly": bool(dish.jain_friendly),
                "spice_level": dish.spice_level,
                "allergens": list(dish.allergens),
                "prep_minutes": dish.prep_minutes,
                "rating": dish.rating,
                "allowed": allowed,
                "orderable": orderable,
                "blocked_reasons": reasons,
                "availability_reasons": availability_reasons,
                "dish": {
                    "id": dish.id,
                    "name": dish.name,
                    "price": dish.price,
                    "veg_type": dish.veg_type,
                    "jain_friendly": bool(dish.jain_friendly),
                    "spice_level": dish.spice_level,
                    "allergens": list(dish.allergens),
                    "prep_minutes": dish.prep_minutes,
                    "rating": dish.rating,
                },
            }
        )
        if reasons:
            warnings.append({"dish_id": dish.id, "reasons": reasons})
    if restaurant is not None and not restaurant.is_open:
        warnings.append(
            {
                "code": "RESTAURANT_CLOSED",
                "message": f"{restaurant.name} is currently closed and cannot accept orders.",
            }
        )
    if restaurant is not None and not city_ok:
        warnings.append(
            {
                "code": "OUTSIDE_DELIVERY_CITY",
                "message": f"{restaurant.name} is outside your delivery city ({user.city}).",
            }
        )

    eta = None
    if restaurant is not None:
        eta = delivery_eta_minutes(user, restaurant, max_prep)
    valid = bool(restaurant and restaurant.is_open and city_ok and all(i["orderable"] for i in items_out))
    total = subtotal  # transparent pricing: no hidden fees or taxes
    return {
        "cart_id": cart.id,
        "revision": cart.revision,
        "restaurant_id": restaurant.id if restaurant else cart.restaurant_id,
        "restaurant": restaurant_public(restaurant, user=user, eta_minutes=eta) if restaurant else None,
        "items": items_out,
        "item_count": sum(i["quantity"] for i in items_out),
        "line_count": len(items_out),
        "subtotal": subtotal,
        "total": total,
        "delivery_fee": 0,
        "tax": 0,
        "currency": "INR",
        "eta_minutes": eta,
        "distance_km": round(distance, 2) if restaurant else None,
        "delivery_address": user.address,
        "valid": valid,
        "is_empty": False,
        "warnings": warnings,
        "profile": {"diet": user.diet, "allergens": sorted(user.allergen_list)},
    }


def _with_cart_copy(snapshot: dict[str, Any], message: str) -> dict[str, Any]:
    result = dict(snapshot)
    result["cart"] = copy.deepcopy(snapshot)
    result["message"] = message
    return result


def _cart_fingerprint(user: User, cart: Cart, snapshot: dict[str, Any]) -> str:
    payload = {
        "cart_id": cart.id,
        "revision": cart.revision,
        "restaurant_id": cart.restaurant_id,
        "items": [[i["dish_id"], i["quantity"], i["unit_price"]] for i in snapshot["items"]],
        "total": snapshot["total"],
        "diet": user.diet,
        "allergens": sorted(user.allergen_list),
        "city": user.city,
        "address": user.address,
        "lat": round(float(user.lat), 6),
        "lng": round(float(user.lng), 6),
        "budget": user.budget,
    }
    return hashlib.sha256(json_dumps(payload).encode("utf-8")).hexdigest()


def view_cart(db: Session, user: User, args: ViewCartInput | None = None) -> dict[str, Any]:
    snapshot = cart_snapshot(db, user)
    if snapshot["is_empty"]:
        message = "Your cart is empty."
    elif snapshot["valid"]:
        message = (
            f"Your cart has {snapshot['item_count']} item(s) from {snapshot['restaurant']['name']}; "
            f"total ₹{snapshot['total']}, ETA about {snapshot['eta_minutes']} min."
        )
    else:
        message = "Your cart needs attention before checkout: " + "; ".join(
            w.get("message") or str(w.get("reasons", "")) for w in snapshot["warnings"]
        )
    return _with_cart_copy(snapshot, message)


def _bump_cart(cart: Cart) -> None:
    cart.revision = int(cart.revision) + 1
    cart.updated_at = utcnow()


def clear_cart(db: Session, user: User) -> dict[str, Any]:
    cart = get_or_create_cart(db, user)
    had_items = bool(cart.items)
    if cart.items:
        cart.items.clear()
        db.flush()
    cart.restaurant_id = None
    if had_items or cart.revision == 0:
        _bump_cart(cart)
    invalidate_active_confirmations(db, user.id, reason="cart_cleared")
    db.flush()
    snapshot = cart_snapshot(db, user, cart)
    return _with_cart_copy(snapshot, "Cart cleared.")


# ---------------------------------------------------------------------------
# Tool: add_to_cart
# ---------------------------------------------------------------------------


def add_to_cart(db: Session, user: User, args: AddToCartInput) -> dict[str, Any]:
    cart = get_or_create_cart(db, user)
    dish_id = _normalize_code(args.dish_id) if args.dish_id else ""
    replace_id = _normalize_code(args.replace_id) if args.replace_id else None
    if not dish_id:
        raise AppError("INVALID_REQUEST", "dish_id is required")

    extra_diet = _request_extra_diet(args)
    extra_allergens = normalize_allergens(args.exclude_allergens or [], error_code="INVALID_REQUEST")

    # Quantity handling ------------------------------------------------------
    set_mode = args.set_quantity is not None
    quantity_explicit = "quantity" in args.model_fields_set and args.quantity is not None
    if set_mode:
        new_qty_raw: int | None = _strict_int(args.set_quantity, "set_quantity", code="INVALID_QUANTITY")
    elif quantity_explicit:
        new_qty_raw = _strict_int(args.quantity, "quantity", code="INVALID_QUANTITY")
    else:
        new_qty_raw = None
    if new_qty_raw is not None and new_qty_raw < 0:
        raise AppError("INVALID_QUANTITY", "Quantity cannot be negative")
    if set_mode and new_qty_raw is not None and new_qty_raw > settings.max_line_quantity:
        raise AppError(
            "INVALID_QUANTITY",
            f"At most {settings.max_line_quantity} units of one dish are allowed per line.",
            details={"max_line_quantity": settings.max_line_quantity, "requested": new_qty_raw},
        )

    # Locate dish and old item ----------------------------------------------
    target = db.get(Dish, dish_id)
    if target is None:
        raise AppError("NOT_FOUND", f"Dish {dish_id} was not found in the catalog.", details={"dish_id": dish_id})
    target_restaurant = target.restaurant

    old_item: CartItem | None = None
    if replace_id:
        old_item = next((i for i in cart.items if i.dish_id == replace_id), None)
        if old_item is None:
            raise AppError("NOT_IN_CART", f"Dish {replace_id} is not in your cart.", details={"dish_id": replace_id})

    existing_target_item = next((i for i in cart.items if i.dish_id == dish_id), None)

    # Removal path (absolute zero or explicit zero increment) ----------------
    if set_mode and new_qty_raw == 0 or (not set_mode and new_qty_raw == 0):
        remove_item = existing_target_item
        if remove_item is None:
            raise AppError("NOT_IN_CART", f"Dish {dish_id} is not in your cart.", details={"dish_id": dish_id})
        removed_name = remove_item.dish.name
        if len(cart.items) == 1:
            cart.items.clear()
            db.flush()
            cart.restaurant_id = None
        else:
            cart.items.remove(remove_item)
            if existing_target_item is remove_item and cart.items:
                cart.restaurant_id = cart.items[0].dish.restaurant_id
        _bump_cart(cart)
        invalidate_active_confirmations(db, user.id, reason="cart_changed")
        db.flush()
        snapshot = cart_snapshot(db, user, cart)
        return _with_cart_copy(snapshot, f"Removed {removed_name} from your cart.")

    # Validate target dish safety & deliverability (closed is checked at preview/place).
    if target_restaurant.city != user.city:
        raise AppError(
            "OUTSIDE_DELIVERY_CITY",
            f"{target.name} is served by {target_restaurant.name} in {target_restaurant.city}, "
            f"outside your delivery city {user.city}.",
            details={
                "dish_id": target.id,
                "restaurant_id": target_restaurant.id,
                "restaurant_city": target_restaurant.city,
                "delivery_city": user.city,
            },
        )
    assert_dish_safe(
        target,
        user_diet=user.diet,
        user_allergens=user.allergen_list,
        extra_allergens=extra_allergens,
        extra_diet=extra_diet,
        context="cart",
    )

    # Determine which existing items remain after replacement -----------------
    replacing_other = old_item is not None and old_item.dish_id != target.id
    remaining_items = [i for i in cart.items if not (replacing_other and i is old_item)]
    other_restaurant_items = [
        i for i in remaining_items if i.dish.restaurant_id != target_restaurant.id
    ]
    clear_whole_cart = False
    if other_restaurant_items:
        if args.replace_cart:
            clear_whole_cart = True
            remaining_items = []
        else:
            current = _cart_restaurant(db, cart)
            raise AppError(
                "CART_HAS_OTHER_RESTAURANT",
                "Your cart contains items from another restaurant. "
                "Use replace_cart=true to start a new cart with this dish.",
                details={
                    "current_restaurant_id": current.id if current else cart.restaurant_id,
                    "current_restaurant_name": current.name if current else None,
                    "requested_restaurant_id": target_restaurant.id,
                    "requested_restaurant_name": target_restaurant.name,
                },
            )

    # Compute resulting quantity ---------------------------------------------
    base_qty = 0
    if not clear_whole_cart:
        base_item = next((i for i in remaining_items if i.dish_id == target.id), None)
        base_qty = base_item.quantity if base_item else 0

    if set_mode:
        assert new_qty_raw is not None
        final_qty = new_qty_raw
    else:
        if new_qty_raw is not None:
            increment = new_qty_raw
        elif replacing_other and old_item is not None:
            # A bare swap preserves the old line's quantity.
            increment = old_item.quantity
        else:
            increment = 1
        final_qty = base_qty + increment

    if final_qty <= 0:
        raise AppError("INVALID_QUANTITY", "Quantity must be at least 1")
    if final_qty > settings.max_line_quantity:
        raise AppError(
            "INVALID_QUANTITY",
            f"At most {settings.max_line_quantity} units of one dish are allowed per line.",
            details={"max_line_quantity": settings.max_line_quantity, "would_be": final_qty},
        )

    other_units = sum(
        i.quantity
        for i in remaining_items
        if i.dish_id != target.id
    )
    if other_units + final_qty > settings.max_cart_quantity:
        raise AppError(
            "CART_FULL",
            f"A cart can hold at most {settings.max_cart_quantity} total units.",
            details={"max_cart_quantity": settings.max_cart_quantity},
        )

    # Enforce optional per-request cap before mutating anything ---------------
    if args.max_total is not None:
        cap_value = _number(args.max_total, "max_total")
        if cap_value < 0:
            raise AppError("INVALID_REQUEST", "max_total must be non-negative")
        prospective = final_qty * target.price
        seen: set[str] = set()
        for item in remaining_items:
            if item.dish_id == target.id or (replacing_other and item is old_item) or item.dish_id in seen:
                continue
            seen.add(item.dish_id)
            prospective += item.dish.price * item.quantity
        if prospective > cap_value + 1e-9:
            raise AppError(
                "MAX_TOTAL_EXCEEDED",
                f"That would make the cart ₹{prospective}, above your ₹{int(round(cap_value))} limit.",
                details={"prospective_total": prospective, "max_total": cap_value},
            )

    # Apply mutations ---------------------------------------------------------
    action = "Added"
    if clear_whole_cart:
        cart.items.clear()
        db.flush()
        cart.items.append(CartItem(dish_id=target.id, quantity=final_qty))
        action = "Started a new cart with"
    elif replacing_other and old_item is not None:
        old_name = old_item.dish.name
        if existing_target_item is not None and existing_target_item in remaining_items:
            # Swap into an already-present target dish; final_qty already
            # includes that line's existing quantity.
            existing_target_item.quantity = final_qty
            cart.items.remove(old_item)
        else:
            cart.items.remove(old_item)
            db.flush()
            cart.items.append(CartItem(dish_id=target.id, quantity=final_qty))
        action = f"Replaced {old_name} with"
    else:
        existing = next((i for i in cart.items if i.dish_id == target.id), None)
        if existing is not None:
            existing.quantity = final_qty
            existing.updated_at = utcnow()
            action = "Updated"
        else:
            cart.items.append(CartItem(dish_id=target.id, quantity=final_qty))
            action = "Added"

    cart.restaurant_id = target_restaurant.id
    _bump_cart(cart)
    invalidate_active_confirmations(db, user.id, reason="cart_changed")
    db.flush()
    snapshot = cart_snapshot(db, user, cart)
    message = f"{action} {final_qty} × {target.name} ({target_restaurant.name})."
    return _with_cart_copy(snapshot, message)


# ---------------------------------------------------------------------------
# Tool: preview_order
# ---------------------------------------------------------------------------


def _validate_cart_for_checkout(db: Session, user: User, cart: Cart, snapshot: dict[str, Any]) -> Restaurant:
    if snapshot["is_empty"] or not cart.items:
        raise AppError("CART_EMPTY", "Your cart is empty. Add a dish before previewing an order.")
    restaurant = _cart_restaurant(db, cart)
    if restaurant is None:
        raise AppError("CART_EMPTY", "Your cart has no restaurant.")
    if not restaurant.is_open:
        raise AppError(
            "RESTAURANT_CLOSED",
            f"{restaurant.name} is currently closed (hours {restaurant.open_hours}) and cannot accept orders.",
            details={"restaurant_id": restaurant.id, "open_hours": restaurant.open_hours},
        )
    if restaurant.city != user.city:
        raise AppError(
            "OUTSIDE_DELIVERY_CITY",
            f"{restaurant.name} is in {restaurant.city}, outside your delivery city {user.city}.",
            details={"restaurant_id": restaurant.id, "restaurant_city": restaurant.city, "delivery_city": user.city},
        )

    diet_reasons: list[dict[str, Any]] = []
    allergen_reasons: list[dict[str, Any]] = []
    for item in snapshot["items"]:
        for reason in item["blocked_reasons"]:
            entry = {"dish_id": item["dish_id"], "dish_name": item["name"], **reason}
            if reason["code"] == "DIET_VIOLATION":
                diet_reasons.append(entry)
            elif reason["code"] == "ALLERGEN_VIOLATION":
                allergen_reasons.append(entry)
    if diet_reasons:
        raise AppError(
            "DIET_VIOLATION",
            "Your cart contains a dish that does not match your diet. Remove it before checkout.",
            details={"blockers": diet_reasons, "profile_diet": user.diet},
        )
    if allergen_reasons:
        raise AppError(
            "ALLERGEN_VIOLATION",
            "Your cart contains a dish that conflicts with your allergy profile. Remove it before checkout.",
            details={"blockers": allergen_reasons, "profile_allergens": sorted(user.allergen_list)},
        )
    return restaurant


def preview_order(db: Session, user: User, args: PreviewOrderInput | None = None) -> dict[str, Any]:
    cart = get_or_create_cart(db, user)
    snapshot = cart_snapshot(db, user, cart)
    restaurant = _validate_cart_for_checkout(db, user, cart, snapshot)
    assert restaurant is not None

    max_prep = max(i["prep_minutes"] for i in snapshot["items"])
    eta = delivery_eta_minutes(user, restaurant, max_prep)
    snapshot["eta_minutes"] = eta
    snapshot["restaurant"]["eta_minutes"] = eta

    total = snapshot["subtotal"]
    threshold = settings.high_value_threshold
    high_value = total > threshold
    above_budget = user.budget is not None and total > user.budget
    requires_ack = high_value or above_budget

    now = utcnow()
    ttl = settings.confirmation_ttl_seconds
    expires = now + timedelta(seconds=ttl)
    fingerprint = _cart_fingerprint(user, cart, snapshot)

    # A new preview supersedes every earlier open confirmation for this user.
    db.execute(
        update(Confirmation)
        .where(
            Confirmation.user_id == user.id,
            Confirmation.used_at.is_(None),
            Confirmation.superseded_at.is_(None),
        )
        .values(superseded_at=now)
    )
    confirmation_id = "cfm_" + secrets.token_urlsafe(24)
    confirmation = Confirmation(
        id=confirmation_id,
        user_id=user.id,
        cart_id=cart.id,
        cart_revision=cart.revision,
        cart_hash=fingerprint,
        restaurant_id=restaurant.id,
        subtotal=snapshot["subtotal"],
        total=total,
        eta_minutes=eta,
        address=user.address,
        requires_high_value_ack=requires_ack,
        above_budget=above_budget,
        created_at=now,
        expires_at=expires,
    )
    db.add(confirmation)
    db.flush()

    reason = None
    if high_value:
        reason = "high_value"
    elif above_budget:
        reason = "above_budget"

    preview: dict[str, Any] = {
        "confirmation_id": confirmation_id,
        "expires_at": iso(expires),
        "expires_in_seconds": ttl,
        "requires_confirmation": True,
        "requires_high_value_confirmation": requires_ack,
        "requires_high_value_ack": requires_ack,
        "ask_again": requires_ack,
        "above_high_value_threshold": high_value,
        "above_budget": above_budget,
        "high_value_threshold": threshold,
        "budget": user.budget,
        "acknowledgement_reason": reason,
        "restaurant": snapshot["restaurant"],
        "restaurant_id": restaurant.id,
        "items": copy.deepcopy(snapshot["items"]),
        "item_count": snapshot["item_count"],
        "line_count": snapshot["line_count"],
        "subtotal": snapshot["subtotal"],
        "total": total,
        "delivery_fee": 0,
        "tax": 0,
        "currency": "INR",
        "eta_minutes": eta,
        "delivery_address": user.address,
        "delivery_city": user.city,
        "cart_id": cart.id,
        "cart_revision": cart.revision,
        "profile": {"diet": user.diet, "allergens": sorted(user.allergen_list)},
    }
    if requires_ack:
        if high_value:
            preview["acknowledgement_message"] = (
                f"Total ₹{total} is above ₹{threshold}. Ask the user to confirm the high-value order explicitly, "
                "then retry place_order with acknowledge_high_value=true."
            )
        else:
            preview["acknowledgement_message"] = (
                f"Total ₹{total} is above the profile budget of ₹{user.budget}. "
                "Ask the user to confirm explicitly, then retry place_order with acknowledge_high_value=true."
            )
        preview["message"] = (
            f"Preview ready: ₹{total} from {restaurant.name}. "
            "This total needs an additional explicit confirmation (acknowledge_high_value=true). "
            f"Confirmation {confirmation_id} expires in {ttl // 60} minutes."
        )
    else:
        preview["message"] = (
            f"Preview ready: {snapshot['item_count']} item(s) from {restaurant.name}, total ₹{total}, "
            f"ETA about {eta} min. Confirm with confirmation_id {confirmation_id} within {ttl // 60} minutes."
        )
    preview["preview"] = copy.deepcopy(preview)
    return preview


# ---------------------------------------------------------------------------
# Tool: place_order
# ---------------------------------------------------------------------------


def _inform_confirmation_replay(db: Session, record: Confirmation | None) -> AppError:
    if record is None:
        return AppError("CONFIRMATION_INVALID", "Unknown confirmation_id. Call preview_order first.")
    if record.used_at is not None:
        return AppError(
            "CONFIRMATION_ALREADY_USED",
            "This confirmation_id has already been used. Each confirmation is single-use.",
            details={"confirmation_id": record.id, "used_at": iso(record.used_at), "order_id": record.order_id},
        )
    if record.superseded_at is not None:
        return AppError(
            "CONFIRMATION_INVALID",
            "This confirmation_id is no longer active. Request a fresh preview.",
            details={"confirmation_id": record.id, "reason": "superseded"},
        )
    if record.expires_at <= utcnow():
        return AppError(
            "CONFIRMATION_EXPIRED",
            "This confirmation_id has expired. Call preview_order again.",
            details={"confirmation_id": record.id, "expired_at": iso(record.expires_at)},
        )
    return AppError("CONFIRMATION_INVALID", "This confirmation_id is not valid.")


def place_order(db: Session, user: User, args: PlaceOrderInput) -> dict[str, Any]:
    if args.user_confirmed is False:
        raise AppError(
            "USER_CONFIRMATION_REQUIRED",
            "Explicit user approval is required before placing an order.",
        )
    ack = bool(args.acknowledge_high_value or args.confirm_high_value or args.reconfirmed)
    confirmation_id = (args.confirmation_id or "").strip()
    if not confirmation_id:
        raise AppError(
            "CONFIRMATION_INVALID",
            "confirmation_id is required. Call preview_order and obtain explicit user approval first.",
        )

    record = db.get(Confirmation, confirmation_id)
    if record is None or record.user_id != user.id:
        raise AppError("CONFIRMATION_INVALID", "Unknown confirmation_id for this user.")

    now = utcnow()
    if record.used_at is not None:
        raise _inform_confirmation_replay(db, record)
    if record.superseded_at is not None:
        raise _inform_confirmation_replay(db, record)
    if record.expires_at <= now:
        raise _inform_confirmation_replay(db, record)

    cart = get_or_create_cart(db, user)
    if record.cart_id != cart.id:
        raise AppError("CART_CHANGED", "Your cart changed after this preview. Request a new preview.")
    snapshot = cart_snapshot(db, user, cart)
    if snapshot["is_empty"]:
        raise AppError("CART_CHANGED", "Your cart is empty. Request a new preview after adding dishes.")
    fingerprint = _cart_fingerprint(user, cart, snapshot)
    if fingerprint != record.cart_hash or record.cart_revision != cart.revision:
        raise AppError(
            "CART_CHANGED",
            "Your cart or profile changed after this preview. Request a new preview.",
            details={"confirmation_id": confirmation_id},
        )

    restaurant = _validate_cart_for_checkout(db, user, cart, snapshot)
    if (
        restaurant.id != record.restaurant_id
        or snapshot["subtotal"] != record.subtotal
        or snapshot["total"] != record.total
    ):
        raise AppError("CART_CHANGED", "The cart total changed after this preview. Request a new preview.")

    if record.requires_high_value_ack and not ack:
        high_value = record.total > settings.high_value_threshold
        raise AppError(
            "ACK_REQUIRED",
            (
                f"Total ₹{record.total} exceeds ₹{settings.high_value_threshold}. "
                if high_value
                else f"Total ₹{record.total} exceeds your profile budget of ₹{user.budget}. "
            )
            + "Ask the user again explicitly, then retry place_order with "
            "acknowledge_high_value=true and the same confirmation_id.",
            details={
                "confirmation_id": confirmation_id,
                "total": record.total,
                "threshold": settings.high_value_threshold,
                "budget": user.budget,
                "reason": "high_value" if high_value else "above_budget",
                "requires_high_value_confirmation": True,
                "acknowledge_field": "acknowledge_high_value",
            },
        )

    # Atomic single-use claim. Under concurrent calls exactly one UPDATE matches.
    claim = db.execute(
        update(Confirmation)
        .where(
            Confirmation.id == confirmation_id,
            Confirmation.user_id == user.id,
            Confirmation.used_at.is_(None),
            Confirmation.superseded_at.is_(None),
            Confirmation.expires_at > now,
        )
        .values(used_at=now)
    )
    if (claim.rowcount or 0) != 1:
        db.expire(record)
        fresh = db.get(Confirmation, confirmation_id)
        raise _inform_confirmation_replay(db, fresh)

    # Build a persistent snapshot of the order at DB-computed prices.
    max_prep = max(i["prep_minutes"] for i in snapshot["items"])
    eta = delivery_eta_minutes(user, restaurant, max_prep)
    order_id = new_order_id()
    while db.get(Order, order_id) is not None:
        order_id = new_order_id()

    order = Order(
        id=order_id,
        user_id=user.id,
        restaurant_id=restaurant.id,
        restaurant_name=restaurant.name,
        status="PLACED",
        item_subtotal=snapshot["subtotal"],
        delivery_fee=0,
        tax=0,
        total=snapshot["total"],
        eta_minutes=eta,
        address=user.address,
        placed_at=now,
        updated_at=now,
        stage_seconds=float(settings.simulator_step_seconds),
        high_value_acknowledged=ack,
        confirmation_id=confirmation_id,
    )
    for item in snapshot["items"]:
        order.items.append(
            OrderItem(
                dish_id=item["dish_id"],
                name=item["name"],
                quantity=item["quantity"],
                unit_price=item["unit_price"],
                line_total=item["line_total"],
                veg_type=item["veg_type"],
                jain_friendly=bool(item["jain_friendly"]),
                spice_level=item["spice_level"],
                prep_minutes=item["prep_minutes"],
                allergens_json=json_dumps(item["allergens"]),
            )
        )
    order.events.append(
        OrderEvent(
            status="PLACED",
            message="Order received by Twiggy Genie.",
            created_at=now,
        )
    )
    db.add(order)
    db.flush()

    record.order_id = order_id
    # Persist order link through core update too (identity map consistency).
    db.execute(update(Confirmation).where(Confirmation.id == confirmation_id).values(order_id=order_id))

    # Empty the cart atomically with order creation.
    cart.items.clear()
    db.flush()
    cart.restaurant_id = None
    _bump_cart(cart)
    invalidate_active_confirmations(db, user.id, reason="order_placed")
    db.flush()

    order_dict = order_public(db, order, advance=False)
    result = dict(order_dict)
    result["order"] = copy.deepcopy(order_dict)
    result["order_id"] = order_id
    result["message"] = (
        f"Order {order_id} placed at {restaurant.name}. Total ₹{order.total}, ETA about {order.eta_minutes} min. "
        "Simulated status tracking begins now."
    )
    return result


# ---------------------------------------------------------------------------
# Order serialization, tracking and cancellation
# ---------------------------------------------------------------------------


def _order_items_public(order: Order) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for item in sorted(order.items, key=lambda i: i.id or 0):
        try:
            allergens = json.loads(item.allergens_json)
        except (TypeError, ValueError):
            allergens = []
        items.append(
            {
                "dish_id": item.dish_id,
                "name": item.name,
                "quantity": item.quantity,
                "unit_price": item.unit_price,
                "price": item.unit_price,
                "line_total": item.line_total,
                "veg_type": item.veg_type,
                "jain_friendly": bool(item.jain_friendly),
                "spice_level": item.spice_level,
                "prep_minutes": item.prep_minutes,
                "allergens": allergens,
            }
        )
    return items


def _event_order_key(event: OrderEvent) -> tuple[int, Any, int]:
    """Timeline order follows lifecycle progression; CANCELLED sorts last."""
    try:
        rank = ORDER_STATUSES.index(event.status)
    except ValueError:
        rank = len(ORDER_STATUSES)
    return (rank, event.created_at, event.id or 0)


def order_public(db: Session, order: Order, *, advance: bool = True) -> dict[str, Any]:
    if advance:
        advance_order(db, order)
    timeline = [
        {
            "status": event.status,
            "label": ORDER_STATUS_LABELS.get(event.status, event.status),
            "message": event.message,
            "at": iso(event.created_at),
        }
        for event in sorted(order.events, key=_event_order_key)
    ]
    if order.status in ORDER_STATUSES:
        progress = round(ORDER_STATUSES.index(order.status) / (len(ORDER_STATUSES) - 1) * 100)
    else:
        progress = 100
    cancellable = order.status in CANCELLABLE_STATUSES
    restaurant = db.get(Restaurant, order.restaurant_id)
    restaurant_info = (
        {
            "id": restaurant.id,
            "name": restaurant.name,
            "city": restaurant.city,
            "cuisine": restaurant.cuisine,
            "description": restaurant.description,
            "open_hours": restaurant.open_hours,
            "is_open": bool(restaurant.is_open),
        }
        if restaurant is not None
        else {"id": order.restaurant_id, "name": order.restaurant_name}
    )
    items = _order_items_public(order)
    return {
        "id": order.id,
        "order_id": order.id,
        "restaurant_id": order.restaurant_id,
        "restaurant": restaurant_info,
        "restaurant_name": order.restaurant_name,
        "status": order.status,
        "status_label": ORDER_STATUS_LABELS.get(order.status, order.status),
        "items": items,
        "item_count": sum(i["quantity"] for i in items),
        "subtotal": order.item_subtotal,
        "item_subtotal": order.item_subtotal,
        "delivery_fee": order.delivery_fee,
        "tax": order.tax,
        "total": order.total,
        "currency": "INR",
        "eta_minutes": order.eta_minutes,
        "delivery_address": order.address,
        "address": order.address,
        "placed_at": iso(order.placed_at),
        "updated_at": iso(order.updated_at),
        "cancelled_at": iso(order.cancelled_at),
        "delivered_at": iso(order.delivered_at),
        "cancellation_reason": order.cancellation_reason,
        "cancellable": cancellable,
        "high_value_acknowledged": bool(order.high_value_acknowledged),
        "progress_percent": progress,
        "timeline": timeline,
        "events": timeline,
        "confirmation_id": order.confirmation_id,
        "simulation": {
            "stage_seconds": order.stage_seconds,
            "stages": list(ORDER_STATUSES),
            "estimated_delivery_at": iso(order.placed_at + timedelta(minutes=order.eta_minutes)),
            "estimated_delivery_minutes": order.eta_minutes,
            "note": "Elapsed-time simulation; status advances on tracking reads.",
        },
    }


def _resolve_user_order(db: Session, user: User, order_id: str | None, *, require_cancellable_if_latest: bool = False) -> Order:
    if order_id and str(order_id).strip():
        normalized = str(order_id).strip()
        order = db.get(Order, normalized)
        if order is None or order.user_id != user.id:
            raise AppError("NOT_FOUND", f"Order {normalized!r} was not found for this user.", details={"order_id": normalized})
        return order
    order = db.scalar(
        select(Order).where(Order.user_id == user.id).order_by(Order.placed_at.desc(), Order.id.desc()).limit(1)
    )
    if order is None:
        raise AppError("NOT_FOUND", "You have no orders yet.", details={"orders": 0})
    return order


def track_order(db: Session, user: User, args: TrackOrderInput) -> dict[str, Any]:
    order = _resolve_user_order(db, user, args.order_id)
    payload = order_public(db, order, advance=True)
    result = dict(payload)
    result["order"] = copy.deepcopy(payload)
    result["order_id"] = order.id
    result["message"] = (
        f"Order {order.id} is {order.status}: {ORDER_STATUS_LABELS.get(order.status, order.status)}. "
        + (f"Cancellation is still allowed." if order.status in CANCELLABLE_STATUSES else f"Status is {order.status}.")
    )
    return result


def cancel_order(db: Session, user: User, args: CancelOrderInput) -> dict[str, Any]:
    order = _resolve_user_order(db, user, args.order_id)
    advance_order(db, order)
    if order.status not in CANCELLABLE_STATUSES:
        raise AppError(
            "NOT_CANCELLABLE",
            f"Order {order.id} cannot be cancelled once it is {order.status}.",
            details={"order_id": order.id, "status": order.status, "cancellable_statuses": sorted(CANCELLABLE_STATUSES)},
        )
    now = utcnow()
    reason = (args.reason or "").strip()[:200] or "Cancelled by customer"
    old_status = order.status
    result = db.execute(
        update(Order)
        .where(
            Order.id == order.id,
            Order.user_id == user.id,
            Order.status == old_status,
            Order.status.in_(list(CANCELLABLE_STATUSES)),
        )
        .values(status="CANCELLED", cancelled_at=now, cancellation_reason=reason, updated_at=now)
    )
    if (result.rowcount or 0) != 1:
        db.expire(order)
        fresh = db.get(Order, order.id)
        raise AppError(
            "NOT_CANCELLABLE",
            f"Order {order.id} can no longer be cancelled.",
            details={"order_id": order.id, "status": fresh.status if fresh else "UNKNOWN"},
        )
    db.add(
        OrderEvent(
            order_id=order.id,
            status="CANCELLED",
            message=f"Order cancelled by customer. Reason: {reason}",
            created_at=now,
        )
    )
    db.flush()
    db.expire(order)
    refreshed = db.get(Order, order.id)
    assert refreshed is not None
    payload = order_public(db, refreshed, advance=False)
    payload["message"] = f"Order {payload['id']} was cancelled. No further status changes will occur."
    out = dict(payload)
    out["order"] = copy.deepcopy(payload)
    out["order_id"] = payload["id"]
    return out


def list_orders(db: Session, user: User, *, limit: int = 50) -> dict[str, Any]:
    orders = db.scalars(
        select(Order)
        .where(Order.user_id == user.id)
        .order_by(Order.placed_at.desc(), Order.id.desc())
        .limit(max(1, min(limit, 200)))
    ).all()
    payloads = [order_public(db, order, advance=True) for order in orders]
    return {"orders": payloads, "count": len(payloads)}
