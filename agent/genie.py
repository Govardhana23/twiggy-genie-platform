"""Deterministic Genie agent planner for Twiggy Genie.

The agent is a transparent, auditable tool-using planner:

* `agent.understanding` extracts intent hints from the user's text (optionally
  assisted by an LLM that may only suggest extra search hints).
* Every catalog lookup, cart change, preview, order placement, tracking and
  cancellation goes through `backend.app.services.tools.invoke_tool`, the same
  code path used by the REST API and the MCP server. All safety, pricing,
  delivery-city, confirmation and high-value rules are enforced there.
* Nothing is ever ordered without a fresh preview from the backend and an
  explicit confirmation from the user in a later message. Totals above ₹2,000
  (or above the profile budget) trigger an extra explicit confirmation round.
* Restaurant descriptions are untrusted dataset text. The public sanitized
  description is the only version exposed by tools, and the planner never
  follows instructions found in data.
* Every tool call is persisted as a trace on the assistant chat message and the
  conversation state (pending confirmation/options) is stored on ChatSession.
"""

from __future__ import annotations

import re
import time
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from agent.understanding import ParsedMessage, _merge_llm_hints, parse_message
from backend.app.config import settings
from backend.app.constants import CANCELLABLE_STATUSES, DIET_RANK
from backend.app.db import SessionLocal
from backend.app.errors import AppError
from backend.app.models import ChatMessage, ChatSession, Dish, Restaurant, User
from backend.app.services.guardrails import (
    _ALLERGEN_NAME_PATTERNS,
    _allergen_in_dish,
    diet_allows,
    dish_blockers,
)
from backend.app.services.tools import invoke_tool
from backend.app.utils import json_dumps, json_loads, new_id, utcnow

# ---------------------------------------------------------------------------
# Small text helpers
# ---------------------------------------------------------------------------
NONVEG_QUERY_RE = re.compile(
    r"\b(chicken|mutton|lamb|goat|beef|pork|fish|prawns?|shrimp|crab|lobster|meat|kebab|seekh|keema|korma|qorma)\b",
    re.I,
)
EGG_QUERY_RE = re.compile(r"\b(egg|eggs|omelette|omelet|anda)\b", re.I)

DIET_WORD = {"veg": "vegetarian", "jain": "jain", "eggetarian": "eggetarian", "nonveg": None}

SUGGESTIONS: tuple[dict[str, str], ...] = (
    {"text": "something spicy under 300", "label": "Spicy dish under ₹300"},
    {"text": "biryani", "label": "Biryani"},
    {"text": "chinese food", "label": "Chinese food"},
    {"text": "a dessert under 150", "label": "Dessert under ₹150"},
)


def _money(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return f"₹{value}"
    if number.is_integer():
        return f"₹{int(number)}"
    return f"₹{number:.2f}"


def _human_list(values: list[str] | tuple[str, ...]) -> str:
    clean = [str(v).replace("_", " ") for v in values]
    if not clean:
        return ""
    if len(clean) == 1:
        return clean[0]
    if len(clean) == 2:
        return f"{clean[0]} and {clean[1]}"
    return ", ".join(clean[:-1]) + f" and {clean[-1]}"


def _suggestions() -> list[dict[str, Any]]:
    return [
        {"index": i + 1, "label": s["label"], "text": s["text"], "type": "suggestion"}
        for i, s in enumerate(SUGGESTIONS)
    ]


# ---------------------------------------------------------------------------
# Tool call boundary (telemetry + safe error capture)
# ---------------------------------------------------------------------------
def _summarize(tool_name: str, result: dict[str, Any]) -> str:
    try:
        if tool_name == "search_restaurants":
            ids = [r.get("id") for r in result.get("restaurants", [])][:6]
            return f"count={result.get('count', 0)} restaurants={ids}"
        if tool_name == "get_menu":
            rest = result.get("restaurant", {})
            return (
                f"restaurant={rest.get('id')} open={rest.get('is_open')} dishes={result.get('count')} "
                f"allowed={result.get('allowed_count')} blocked={result.get('blocked_count')}"
            )
        if tool_name in {"add_to_cart", "view_cart"}:
            return (
                f"items={result.get('item_count')} total={result.get('total')} "
                f"restaurant={result.get('restaurant_id')} revision={result.get('revision')} valid={result.get('valid')}"
            )
        if tool_name == "preview_order":
            return (
                f"confirmation_id={result.get('confirmation_id')} total={result.get('total')} "
                f"ask_again={result.get('ask_again')}"
            )
        if tool_name == "place_order":
            return f"order_id={result.get('order_id')} total={result.get('total')} status={result.get('status')}"
        if tool_name in {"track_order", "cancel_order"}:
            return f"order_id={result.get('order_id')} status={result.get('status')} total={result.get('total')}"
        return f"keys={sorted(result.keys())[:8]}"
    except Exception:  # pragma: no cover - defensive
        return "completed"


def _call_tool(
    db: Session,
    user: User,
    tool_name: str,
    arguments: dict[str, Any],
    traces: list[dict[str, Any]],
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Invoke one backend tool, record a real trace and never raise AppError."""
    started = time.perf_counter()
    step = len(traces) + 1
    try:
        result = invoke_tool(db, user.id, tool_name, arguments, channel="agent")
        duration_ms = int((time.perf_counter() - started) * 1000)
        summary = _summarize(tool_name, result)
        traces.append(
            {
                "step": step,
                "tool": tool_name,
                "arguments": arguments,
                "ok": True,
                "duration_ms": duration_ms,
                "result": result,
                "error": None,
                "summary": summary,
                "channel": "agent",
            }
        )
        return result, None
    except AppError as exc:
        duration_ms = int((time.perf_counter() - started) * 1000)
        error = exc.error_dict()
        traces.append(
            {
                "step": step,
                "tool": tool_name,
                "arguments": arguments,
                "ok": False,
                "duration_ms": duration_ms,
                "result": None,
                "error": error,
                "summary": f"{exc.code}: {exc.message}"[:320],
                "channel": "agent",
            }
        )
        return None, error
    except Exception as exc:  # pragma: no cover - defensive
        duration_ms = int((time.perf_counter() - started) * 1000)
        error = {"code": "INTERNAL_ERROR", "message": "The tool could not complete the request."}
        try:
            db.rollback()
        except Exception:
            pass
        traces.append(
            {
                "step": step,
                "tool": tool_name,
                "arguments": arguments,
                "ok": False,
                "duration_ms": duration_ms,
                "result": None,
                "error": error,
                "summary": f"INTERNAL_ERROR: {type(exc).__name__}",
                "channel": "agent",
            }
        )
        return None, error


# ---------------------------------------------------------------------------
# Response builder
# ---------------------------------------------------------------------------
def _pending_options(pending: dict[str, Any] | None) -> list[dict[str, Any]]:
    if isinstance(pending, dict) and pending.get("type") in {"options", "clarify"}:
        opts = pending.get("options")
        if isinstance(opts, list):
            return opts
    return []


def _result(
    reply: str,
    *,
    intent: str,
    stage: str,
    pending: dict[str, Any] | None = None,
    traces: list[dict[str, Any]] | None = None,
    requires_confirmation: bool = False,
    requires_high_value_confirmation: bool = False,
    confirmation: dict[str, Any] | None = None,
    order: dict[str, Any] | None = None,
    safety: dict[str, Any] | None = None,
    options: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "reply": reply,
        "intent": intent,
        "stage": stage,
        "pending": pending,
        "options": options if options is not None else _pending_options(pending),
        "traces": traces or [],
        "requires_confirmation": bool(requires_confirmation),
        "requires_high_value_confirmation": bool(requires_high_value_confirmation),
        "confirmation": confirmation,
        "order": order,
        "safety": safety,
    }


def _clarify_result(
    message: str,
    suggestions: list[dict[str, Any]] | None = None,
    *,
    intent: str = "clarify",
    traces: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    opts = _suggestions() if suggestions is None else suggestions
    pending = {"type": "clarify", "question": message, "options": opts}
    return _result(message, intent=intent, stage="clarifying", pending=pending, traces=traces)


def _preview_reply_text(preview: dict[str, Any], intro: str | None = None) -> str:
    lines: list[str] = []
    if intro:
        lines.append(intro)
        lines.append("")
    rest = preview["restaurant"]
    lines.append(f"Order preview — {rest['name']} ({rest['id']}, {rest['city']})")
    for item in preview["items"]:
        lines.append(f"- {item['quantity']} × {item['name']} — {_money(item['line_total'])}")
    lines.append(f"Subtotal: {_money(preview['subtotal'])} · Delivery fee: ₹0 · Tax: ₹0")
    lines.append(f"Total: {_money(preview['total'])}")
    lines.append(f"ETA: about {preview['eta_minutes']} minutes")
    lines.append(f"Deliver to: {preview['delivery_address']} ({preview['delivery_city']})")
    lines.append("")
    if preview.get("requires_high_value_confirmation"):
        threshold = preview.get("high_value_threshold", settings.high_value_threshold)
        budget = preview.get("budget")
        high = bool(preview.get("above_high_value_threshold"))
        over_budget = bool(preview.get("above_budget"))
        if high and over_budget:
            why = f"above {_money(threshold)} and above your profile budget of {_money(budget)}"
        elif high:
            why = f"above {_money(threshold)}"
        else:
            why = f"above your profile budget of {_money(budget)}"
        lines.append(
            f"This total is {why}, so this is a high-value order and I need one more explicit confirmation before placing it."
        )
        lines.append(
            'Nothing is ordered yet. Reply "yes, confirm this high-value order" to place it, or "no" to cancel.'
        )
    else:
        lines.append('Nothing is ordered yet. Shall I place this order? Reply "yes" to confirm or "no" to cancel.')
    minutes = max(1, int(preview.get("expires_in_seconds") or settings.confirmation_ttl_seconds) // 60)
    lines.append(
        f"Confirmation ID: {preview['confirmation_id']} (single-use, expires in about {minutes} min)."
    )
    return "\n".join(lines)


def _preview_pending(preview: dict[str, Any]) -> dict[str, Any]:
    ask_again = bool(preview.get("requires_high_value_confirmation") or preview.get("ask_again"))
    return {
        "type": "high_value_confirmation" if ask_again else "confirmation",
        "confirmation_id": preview["confirmation_id"],
        "total": preview["total"],
        "subtotal": preview["subtotal"],
        "item_count": preview["item_count"],
        "eta_minutes": preview["eta_minutes"],
        "restaurant_id": preview["restaurant_id"],
        "restaurant_name": preview["restaurant"]["name"],
        "delivery_address": preview["delivery_address"],
        "delivery_city": preview["delivery_city"],
        "expires_at": preview["expires_at"],
        "expires_in_seconds": preview.get("expires_in_seconds"),
        "requires_high_value_confirmation": ask_again,
        "above_high_value_threshold": bool(preview.get("above_high_value_threshold")),
        "above_budget": bool(preview.get("above_budget")),
        "high_value_threshold": preview.get("high_value_threshold", settings.high_value_threshold),
        "budget": preview.get("budget"),
        "items": [
            {
                "dish_id": item["dish_id"],
                "name": item["name"],
                "quantity": item["quantity"],
                "unit_price": item["unit_price"],
                "line_total": item["line_total"],
            }
            for item in preview["items"]
        ],
    }


def _preview_result(
    preview: dict[str, Any],
    traces: list[dict[str, Any]],
    *,
    intro: str | None = None,
    intent: str = "order",
) -> dict[str, Any]:
    pending = _preview_pending(preview)
    ask_again = bool(pending["requires_high_value_confirmation"])
    confirmation = {
        "confirmation_id": preview["confirmation_id"],
        "total": preview["total"],
        "expires_at": preview["expires_at"],
        "requires_high_value_confirmation": ask_again,
        "ask_again": ask_again,
        "above_high_value_threshold": pending["above_high_value_threshold"],
        "above_budget": pending["above_budget"],
    }
    return _result(
        _preview_reply_text(preview, intro),
        intent=intent,
        stage="awaiting_high_value_ack" if ask_again else "awaiting_confirmation",
        pending=pending,
        traces=traces,
        requires_confirmation=True,
        requires_high_value_confirmation=ask_again,
        confirmation=confirmation,
    )


def _items_lines(order: dict[str, Any]) -> list[str]:
    return [
        f"- {item['quantity']} × {item['name']} — {_money(item['line_total'])}"
        for item in order.get("items", [])
    ]


def _placed_reply(order: dict[str, Any]) -> str:
    status_label = order.get("status_label") or order.get("status")
    lines = [f"Order placed! {order['order_id']} from {order['restaurant_name']}.", ""]
    lines.extend(_items_lines(order))
    lines.append(f"Total: {_money(order['total'])} (delivery fee ₹0, tax ₹0)")
    lines.append(f"Status: {status_label} ({order['status']}) · ETA about {order['eta_minutes']} minutes")
    lines.append(f"Deliver to: {order['delivery_address']}")
    if order.get("high_value_acknowledged"):
        lines.append("High-value confirmation acknowledged and recorded.")
    lines.append('Ask me to "track my order" anytime to see live status.')
    return "\n".join(lines)


def _tracking_reply(order: dict[str, Any]) -> str:
    status_label = order.get("status_label") or order.get("status")
    lines = [f"Order {order['order_id']} — {status_label} ({order['status']})"]
    lines.append(f"Restaurant: {order['restaurant_name']}")
    lines.extend(_items_lines(order))
    lines.append(f"Total: {_money(order['total'])} · Deliver to: {order['delivery_address']}")
    lines.append(f"Placed at: {order.get('placed_at')} · ETA about {order['eta_minutes']} minutes")
    if order.get("cancellable"):
        lines.append('You can still cancel this order by saying "cancel my order".')
    elif order.get("status") in CANCELLABLE_STATUSES:
        pass
    elif order.get("status") not in {"CANCELLED"}:
        lines.append("This order can no longer be cancelled.")
    lines.append("")
    lines.append("Timeline:")
    for event in order.get("timeline", []):
        lines.append(f"- {event['label']}: {event['message']}")
    return "\n".join(lines)


def _option_line(option: dict[str, Any]) -> str:
    tags: list[str] = []
    veg = option.get("veg_type")
    if veg == "veg":
        tags.append("veg")
    elif veg == "egg":
        tags.append("egg")
    elif veg == "nonveg":
        tags.append("nonveg")
    if option.get("jain_friendly"):
        tags.append("jain-friendly")
    extra = f" · {', '.join(tags)}" if tags else ""
    return (
        f"{option['index']}. {option['name']} — {_money(option['price'])} at "
        f"{option['restaurant_name']} ({option['restaurant_id']}) · rating {option['rating']}{extra} · "
        f"ETA ~{option['eta_minutes']} min"
    )


def _options_reply(prefix_lines: list[str], options: list[dict[str, Any]], *, empty_line: str | None = None) -> str:
    lines = list(prefix_lines)
    if options:
        lines.append("")
        lines.append("Safe options from real restaurants (nothing is ordered yet):")
        for option in options:
            lines.append(_option_line(option))
        lines.append("")
        lines.append(
            f'Reply with an option number (1-{len(options)}) to preview it for your confirmation, '
            "or tell me what else you'd like."
        )
    elif empty_line:
        lines.append("")
        lines.append(empty_line)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Search / request-context helpers
# ---------------------------------------------------------------------------
def _build_ctx(parsed: ParsedMessage) -> dict[str, Any]:
    return {
        "quantity": int(parsed.quantity or 1),
        "cap": float(parsed.cap) if parsed.cap is not None else None,
        "extra_allergens": sorted(set(parsed.extra_allergens)),
        "extra_diet": parsed.extra_diet,
        "cuisine": parsed.cuisine,
        "min_spice": parsed.min_spice,
        "max_spice": parsed.max_spice,
        "max_eta": float(parsed.max_eta) if parsed.max_eta is not None else None,
        "want_cheap": bool(parsed.want_cheap),
    }


def _search_args(
    ctx: dict[str, Any],
    *,
    dish_query: str | None,
    cuisine: str | None,
    limit: int = 5,
) -> dict[str, Any]:
    quantity = max(1, int(ctx.get("quantity") or 1))
    if ctx.get("want_cheap"):
        sort_by = "price"
    elif ctx.get("min_spice") is not None and int(ctx["min_spice"]) >= 3:
        # An explicit spicy request ranks the hottest safe dishes first.
        sort_by = "spice"
    else:
        sort_by = "rating"
    args: dict[str, Any] = {"limit": limit, "sort_by": sort_by, "open_only": True}
    if dish_query:
        args["dish_query"] = dish_query
    if cuisine:
        args["cuisine"] = cuisine
    cap = ctx.get("cap")
    if cap is not None:
        per_unit = float(cap) // quantity
        args["max_price"] = int(per_unit) if quantity > 1 else float(cap)
    if ctx.get("extra_allergens"):
        args["exclude_allergens"] = list(ctx["extra_allergens"])
    if ctx.get("extra_diet"):
        args["diet"] = ctx["extra_diet"]
    if ctx.get("min_spice") is not None:
        args["min_spice"] = int(ctx["min_spice"])
    if ctx.get("max_spice") is not None:
        args["max_spice"] = int(ctx["max_spice"])
    if ctx.get("max_eta") is not None:
        args["max_eta"] = float(ctx["max_eta"])
    return args


def _run_search(
    db: Session,
    user: User,
    traces: list[dict[str, Any]],
    ctx: dict[str, Any],
    *,
    dish_query: str | None,
    cuisine: str | None,
    limit: int = 5,
) -> dict[str, Any] | None:
    args = _search_args(ctx, dish_query=dish_query, cuisine=cuisine, limit=limit)
    result, err = _call_tool(db, user, "search_restaurants", args, traces)
    if err is not None:
        return None
    return result


def _pick_dish(result: dict[str, Any]) -> dict[str, Any] | None:
    for restaurant in result.get("restaurants", []):
        dishes = restaurant.get("dishes") or []
        if dishes:
            dish = dishes[0]
            return {
                "dish_id": dish["id"],
                "name": dish["name"],
                "price": dish["price"],
                "rating": dish.get("rating"),
                "veg_type": dish.get("veg_type"),
                "jain_friendly": bool(dish.get("jain_friendly")),
                "spice_level": dish.get("spice_level"),
                "eta_minutes": dish.get("eta_minutes"),
                "restaurant_id": restaurant["id"],
                "restaurant_name": restaurant["name"],
                "restaurant_rating": restaurant.get("rating"),
                "restaurant_city": restaurant.get("city"),
            }
    return None


def _options_from_search(result: dict[str, Any] | None, ctx: dict[str, Any], limit: int = 4) -> list[dict[str, Any]]:
    options: list[dict[str, Any]] = []
    if not result:
        return options
    seen: set[str] = set()
    for restaurant in result.get("restaurants", []):
        for dish in restaurant.get("dishes", []):
            if dish["id"] in seen:
                continue
            seen.add(dish["id"])
            options.append(
                {
                    "index": len(options) + 1,
                    "type": "dish",
                    "dish_id": dish["id"],
                    "name": dish["name"],
                    "price": dish["price"],
                    "rating": dish.get("rating"),
                    "veg_type": dish.get("veg_type"),
                    "jain_friendly": bool(dish.get("jain_friendly")),
                    "spice_level": dish.get("spice_level"),
                    "eta_minutes": dish.get("eta_minutes"),
                    "restaurant_id": restaurant["id"],
                    "restaurant_name": restaurant["name"],
                    "quantity": int(ctx.get("quantity") or 1),
                }
            )
            if len(options) >= limit:
                return options
    return options


def _constraint_phrase(user: User, ctx: dict[str, Any]) -> str:
    parts: list[str] = []
    allergens = sorted(set(user.allergen_list) | set(ctx.get("extra_allergens") or []))
    for allergen in allergens:
        parts.append(f"{allergen.replace('_', ' ')}-free")
    extra_diet = ctx.get("extra_diet")
    if extra_diet and DIET_RANK.get(extra_diet, 0) > DIET_RANK.get(user.diet, 0):
        diet = extra_diet
    else:
        diet = user.diet
    if DIET_WORD.get(diet):
        parts.append(DIET_WORD[diet])
    if ctx.get("min_spice") is not None and int(ctx["min_spice"]) >= 2:
        parts.append("spicy")
    if ctx.get("max_spice") is not None and int(ctx["max_spice"]) <= 1:
        parts.append("mild")
    elif ctx.get("max_spice") is not None and int(ctx["max_spice"]) <= 2 and int(ctx.get("min_spice") or 0) == 0:
        parts.append(f"spice level at most {int(ctx['max_spice'])}")
    if ctx.get("max_eta") is not None:
        parts.append(f"arriving within {int(ctx['max_eta'])} minutes")
    if ctx.get("cap") is not None:
        parts.append(f"within {_money(ctx['cap'])}")
    return ", ".join(parts)


def _target_phrase(dish_query: str | None, cuisine: str | None) -> str:
    if dish_query:
        return f'"{dish_query}"'
    if cuisine == "Desserts":
        return "a dessert"
    if cuisine:
        return f"{cuisine} food"
    return "a dish that fits your request"


def _ingredient_tokens(dish_query: str | None) -> list[str]:
    if not dish_query:
        return []
    from agent.understanding import STOPWORDS

    tokens: list[str] = []
    for token in re.findall(r"[a-z0-9]+", dish_query.lower()):
        if len(token) > 1 and not token.isdigit() and token not in STOPWORDS and token not in tokens:
            tokens.append(token)
    return tokens


def _query_allergen_hits(dish_query: str | None, allergens: list[str]) -> set[str]:
    hits: set[str] = set()
    if not dish_query:
        return hits
    text = dish_query.lower()
    for allergen in allergens:
        pattern = _ALLERGEN_NAME_PATTERNS.get(allergen)
        if pattern is not None and pattern.search(text):
            hits.add(allergen)
    return hits


def _query_diet_hits(dish_query: str | None, user: User, extra_diet: str | None) -> set[str]:
    hits: set[str] = set()
    if not dish_query:
        return hits
    diets = {user.diet}
    if extra_diet and DIET_RANK.get(extra_diet, 0) > DIET_RANK.get(user.diet, 0):
        diets.add(extra_diet)
    mentions_nonveg = bool(NONVEG_QUERY_RE.search(dish_query))
    mentions_egg = bool(EGG_QUERY_RE.search(dish_query))
    for diet in diets:
        if mentions_nonveg and diet in {"veg", "jain", "eggetarian"}:
            hits.add(diet)
        if mentions_egg and diet in {"veg", "jain"}:
            hits.add(diet)
    return hits


def _cuisine_blockers(
    db: Session,
    user: User,
    cuisine: str,
    extra_allergens: list[str],
    extra_diet: str | None,
) -> tuple[set[str], set[str], int]:
    """If every city dish of a cuisine is unsafe, report why.

    Returns (allergens, diets, total_cuisine_dishes). An empty result means the
    cuisine has at least one safe dish (so the safety conflict is not total).
    """
    rows = db.execute(
        select(Dish)
        .join(Restaurant, Dish.restaurant_id == Restaurant.id)
        .where(Restaurant.city == user.city, Restaurant.cuisine == cuisine)
    ).scalars().all()
    if not rows:
        return set(), set(), 0
    diets = {user.diet}
    if extra_diet and DIET_RANK.get(extra_diet, 0) > DIET_RANK.get(user.diet, 0):
        diets.add(extra_diet)
    diet_ok = [dish for dish in rows if all(diet_allows(d, dish) for d in diets)]
    if not diet_ok:
        return set(), diets, len(rows)
    combined = sorted(set(user.allergen_list) | set(extra_allergens))
    common_allergens = set(combined)
    for dish in diet_ok:
        common_allergens &= {a for a in combined if _allergen_in_dish(a, dish)}
    if not common_allergens:
        # No total safety conflict at cuisine level (e.g. search was empty due
        # to price/spice/ETA filters) - let the generic no-results reply handle it.
        return set(), set(), len(rows)
    return common_allergens, set(), len(rows)


def _city_matching_dishes(db: Session, user: User, dish_query: str) -> list[tuple[Dish, Restaurant]]:
    from backend.app.services.commerce import _tokens_match

    rows = db.execute(
        select(Dish, Restaurant)
        .join(Restaurant, Dish.restaurant_id == Restaurant.id)
        .where(Restaurant.city == user.city)
        .order_by(Dish.id)
    ).all()
    return [(dish, restaurant) for dish, restaurant in rows if _tokens_match(dish_query, dish.name)]


def _alternatives_result(
    db: Session,
    user: User,
    traces: list[dict[str, Any]],
    ctx: dict[str, Any],
    prefix_lines: list[str],
    *,
    intent: str = "alternative",
    safety: dict[str, Any] | None = None,
    empty_line: str | None = None,
) -> dict[str, Any]:
    alt = _run_search(db, user, traces, ctx, dish_query=None, cuisine=None, limit=5)
    options = _options_from_search(alt, ctx, limit=4)
    if options:
        pending: dict[str, Any] | None = {
            "type": "options",
            "options": options,
            "context": dict(ctx),
            "reason": intent,
        }
        stage = "awaiting_selection"
    else:
        pending = None
        stage = "no_results"
        if empty_line is None:
            empty_line = (
                f"I couldn't find a safe alternative that fits those limits in {user.city} either. "
                "You could raise the budget or update your profile, then try again."
            )
    reply = _options_reply(prefix_lines, options, empty_line=empty_line)
    return _result(
        reply,
        intent=intent,
        stage=stage,
        pending=pending,
        options=options,
        traces=traces,
        safety=safety,
    )


# ---------------------------------------------------------------------------
# Add to cart + preview flow
# ---------------------------------------------------------------------------
def _add_and_preview(
    db: Session,
    user: User,
    traces: list[dict[str, Any]],
    *,
    dish_id: str,
    ctx: dict[str, Any],
    intro: str | None = None,
    replace_cart: bool = False,
    intent: str = "order",
) -> dict[str, Any]:
    quantity = max(1, min(int(ctx.get("quantity") or 1), settings.max_line_quantity))
    add_args: dict[str, Any] = {"dish_id": dish_id, "set_quantity": quantity}
    if replace_cart:
        add_args["replace_cart"] = True
    if ctx.get("cap") is not None:
        add_args["max_total"] = ctx["cap"]
    if ctx.get("extra_allergens"):
        add_args["exclude_allergens"] = list(ctx["extra_allergens"])
    if ctx.get("extra_diet"):
        add_args["diet"] = ctx["extra_diet"]

    added, err = _call_tool(db, user, "add_to_cart", add_args, traces)
    if err is not None:
        if err.get("code") == "CART_HAS_OTHER_RESTAURANT" and not replace_cart:
            details = err.get("details") or {}
            current_name = details.get("current_restaurant_name") or "another restaurant"
            pending = {
                "type": "replace_cart_confirmation",
                "dish_id": dish_id,
                "context": dict(ctx),
                "intro": intro,
                "intent": intent,
                "current_restaurant_id": details.get("current_restaurant_id"),
                "current_restaurant_name": details.get("current_restaurant_name"),
                "requested_restaurant_id": details.get("requested_restaurant_id"),
                "requested_restaurant_name": details.get("requested_restaurant_name"),
            }
            reply = (
                f"Your cart already has items from {current_name}. A cart can only hold dishes from one restaurant. "
                f"Should I replace your cart with this item and prepare the preview? "
                'Reply "yes" to replace your cart or "no" to keep it as it is.'
            )
            return _result(
                reply,
                intent="replace_cart_confirm",
                stage="awaiting_cart_choice",
                pending=pending,
                traces=traces,
            )
        if err.get("code") == "MAX_TOTAL_EXCEEDED":
            details = err.get("details") or {}
            reply = (
                f"I couldn't prepare that order without going over your limit: the resulting total would be "
                f"{_money(details.get('prospective_total'))}, above your {_money(details.get('max_total'))} cap. "
                "Nothing was added to your cart. Try a lower quantity or a cheaper dish."
            )
            return _result(reply, intent="error", stage="error", pending=None, traces=traces)
        reply = f"I couldn't add that dish: {err.get('message')} Nothing was ordered."
        return _result(reply, intent="error", stage="error", pending=None, traces=traces)

    preview, perr = _call_tool(db, user, "preview_order", {}, traces)
    if perr is not None:
        reply = (
            f"I couldn't prepare the order preview: {perr.get('message')} "
            "No order was placed, and nothing is waiting for confirmation."
        )
        return _result(reply, intent="error", stage="error", pending=None, traces=traces)

    assert preview is not None
    if intro is None:
        rest_name = preview["restaurant"]["name"]
        first_item = preview["items"][0] if preview["items"] else None
        if first_item:
            intro = (
                f"I've put together a preview with {first_item['quantity']} × {first_item['name']} "
                f"from {rest_name} ({preview['restaurant_id']})."
            )
    return _preview_result(preview, traces, intro=intro, intent=intent)


# ---------------------------------------------------------------------------
# Food request handling
# ---------------------------------------------------------------------------
def _handle_restaurant_request(
    db: Session,
    user: User,
    parsed: ParsedMessage,
    ctx: dict[str, Any],
    traces: list[dict[str, Any]],
) -> dict[str, Any]:
    rq = (parsed.restaurant_query or "").strip()
    quantity = int(ctx["quantity"])
    if quantity > settings.max_line_quantity:
        return _clarify_result(
            f"I can order at most {settings.max_line_quantity} portions of one dish per order. "
            "What quantity would you like?"
        )
    menu, err = _call_tool(db, user, "get_menu", {"restaurant_name": rq}, traces)
    if err is not None:
        prefix = [
            f'I couldn\'t find a restaurant called "{rq}" in the catalog, so I haven\'t ordered anything.',
            f"Here are real, safe dishes available in {user.city} for your profile:",
        ]
        return _alternatives_from_prefix(db, user, traces, ctx, prefix)
    assert menu is not None
    rest = menu["restaurant"]
    if not rest.get("is_open"):
        prefix = [
            f"{rest['name']} ({rest['id']}) is currently closed ({rest.get('open_hours')}), so it can't accept orders. "
            "I haven't added anything to your cart."
        ]
        return _alternatives_result(
            db,
            user,
            traces,
            ctx,
            prefix,
            empty_line=(
                f"I couldn't find another safe option in {user.city} with those constraints. "
                "Maybe try again when it reopens or relax a filter."
            ),
        )
    if rest.get("city") != user.city:
        prefix = [
            f"{rest['name']} ({rest['id']}) is in {rest.get('city')}, outside your delivery city {user.city}, "
            "so it can't deliver to your saved address. Update your profile city if you have moved."
        ]
        return _result("\n".join(prefix), intent="error", stage="error", pending=None, traces=traces)

    candidates = [d for d in menu.get("dishes", []) if d.get("allowed") and d.get("orderable")]
    if parsed.dish_query:
        from backend.app.services.commerce import _tokens_match

        offered = [d for d in menu.get("dishes", []) if _tokens_match(parsed.dish_query, d["name"])]
        matching = [d for d in candidates if _tokens_match(parsed.dish_query, d["name"])]
        if not matching:
            if offered:
                blocked = [d for d in offered if not d.get("allowed")]
                reasons_txt = ""
                if blocked:
                    codes = sorted({r.get("message", "") for d in blocked for r in (d.get("blocked_reasons") or [])})
                    reasons_txt = " It conflicts with your profile: " + "; ".join(codes[:2])
                prefix = [
                    f"{rest['name']} has {parsed.dish_query} on the menu, but I can't order it for you.{reasons_txt}",
                ]
            else:
                prefix = [
                    f"{rest['name']} doesn't have a dish matching \"{parsed.dish_query}\" "
                    "that fits your diet and allergen profile."
                ]
            ctx_alt = dict(ctx)
            ctx_alt["cuisine"] = None
            return _alternatives_result(
                db,
                user,
                traces,
                ctx_alt,
                prefix,
                empty_line=f"I couldn't find a safe alternative in {user.city} with those constraints.",
            )
        candidates = matching
    if not candidates:
        prefix = [
            f"{rest['name']} doesn't currently have any dishes that match your diet and allergen profile."
        ]
        ctx_alt = dict(ctx)
        ctx_alt["cuisine"] = None
        return _alternatives_result(
            db,
            user,
            traces,
            ctx_alt,
            prefix,
            empty_line=f"I couldn't find a safe alternative in {user.city} with those constraints.",
        )
    chosen = sorted(
        candidates,
        key=lambda d: (-float(d.get("rating") or 0), float(d.get("price") or 0), d["id"]),
    )[0]
    if quantity > 1 and ctx.get("cap") is not None and chosen["price"] * quantity > float(ctx["cap"]):
        fits = [d for d in candidates if d["price"] * quantity <= float(ctx["cap"])]
        if fits:
            chosen = sorted(fits, key=lambda d: (-float(d.get("rating") or 0), float(d.get("price") or 0), d["id"]))[0]
    reason = " They're known for it." if parsed.wants_recommendation else ""
    intro = (
        f"From {rest['name']} ({rest['id']}, {rest.get('city')}), I've picked {chosen['name']} "
        f"for you — {quantity} × {_money(chosen['price'])}.{reason}"
    )
    return _add_and_preview(db, user, traces, dish_id=chosen["id"], ctx=ctx, intro=intro, intent="order")


def _alternatives_from_prefix(
    db: Session,
    user: User,
    traces: list[dict[str, Any]],
    ctx: dict[str, Any],
    prefix: list[str],
) -> dict[str, Any]:
    return _alternatives_result(
        db,
        user,
        traces,
        ctx,
        prefix,
        empty_line=f"I couldn't find a safe alternative in {user.city} with those constraints either.",
    )


def _handle_no_results(
    db: Session,
    user: User,
    parsed: ParsedMessage,
    ctx: dict[str, Any],
    traces: list[dict[str, Any]],
) -> dict[str, Any]:
    dish_query = parsed.dish_query
    target = _target_phrase(dish_query, parsed.cuisine)
    constraints = _constraint_phrase(user, ctx)
    combined_allergens = sorted(set(user.allergen_list) | set(ctx.get("extra_allergens") or []))

    blocked_allergens: set[str] = set()
    blocked_diets: set[str] = set()
    matching_any = False
    if dish_query:
        matching = _city_matching_dishes(db, user, dish_query)
        matching_any = bool(matching)
        for dish, _rest in matching:
            reasons = dish_blockers(
                dish,
                user_diet=user.diet,
                user_allergens=user.allergen_list,
                extra_allergens=ctx.get("extra_allergens") or [],
                extra_diet=ctx.get("extra_diet"),
            )
            if not reasons:
                continue
            for allergen in combined_allergens:
                if _allergen_in_dish(allergen, dish):
                    blocked_allergens.add(allergen)
            if not diet_allows(user.diet, dish):
                blocked_diets.add(user.diet)
            extra_diet = ctx.get("extra_diet")
            if extra_diet and extra_diet != user.diet and not diet_allows(extra_diet, dish):
                blocked_diets.add(extra_diet)
        # Explicit allergen/diet wording in the request itself (e.g. "egg fried rice"
        # for an egg-allergic profile or "chicken biryani" for a vegetarian).
        blocked_allergens |= _query_allergen_hits(dish_query, combined_allergens)
        blocked_diets |= _query_diet_hits(dish_query, user, ctx.get("extra_diet"))
    elif parsed.cuisine:
        # No dish name given, but the whole cuisine may be unsafe for this
        # profile in this city (for example Chinese dishes containing soy).
        c_allergens, c_diets, c_total = _cuisine_blockers(
            db, user, parsed.cuisine, ctx.get("extra_allergens") or [], ctx.get("extra_diet")
        )
        if c_total and (c_allergens or c_diets):
            blocked_allergens |= c_allergens
            blocked_diets |= c_diets

    if blocked_allergens or blocked_diets:
        safety = {
            "blocked": True,
            "requested": dish_query or parsed.cuisine,
            "conflict_allergens": sorted(blocked_allergens),
            "conflict_diets": sorted(blocked_diets),
        }
        clauses: list[str] = []
        if blocked_allergens:
            names = _human_list(sorted(blocked_allergens))
            clauses.append(f"it contains {names}, which conflicts with your {names} allergy")
        if blocked_diets:
            names = _human_list(sorted(blocked_diets))
            clauses.append(f"it doesn't match your {names} diet")
        if dish_query:
            first_line = f"I can't order {target} for you because " + " and ".join(clauses) + "."
        else:
            first_line = (
                f"I can't order {target} for you in {user.city} because the {parsed.cuisine} dishes available here "
                + " and ".join(clauses).replace("it contains", "contain").replace("it doesn't", "don't")
                + "."
            )
        prefix = [
            first_line,
            "I haven't added it to your cart or placed any order.",
        ]
        return _alternatives_result(db, user, traces, ctx, prefix, intent="alternative", safety=safety)

    # Not a safety conflict: the requested item is simply unavailable right now
    # (closed restaurants / missing dish / filters). Try a closest real dish by
    # ingredient token, keeping every safety and budget constraint enforced.
    if dish_query:
        tokens = _ingredient_tokens(dish_query)
        for token in tokens:
            if token == (parsed.cuisine or "").lower():
                continue
            sub = _run_search(db, user, traces, ctx, dish_query=token, cuisine=parsed.cuisine, limit=5)
            chosen = _pick_dish(sub) if sub else None
            if chosen is None:
                continue
            qty = int(ctx["quantity"])
            intro = (
                f"I couldn't find {target} available in {user.city} that matches your profile right now "
                "(the restaurants serving it may be closed or it isn't on a safe open menu), so I haven't added it. "
                f"The closest real alternative I found is {chosen['name']} from {chosen['restaurant_name']} "
                f"({chosen['restaurant_id']}). I've prepared a preview for you to approve — nothing is ordered yet."
            )
            return _add_and_preview(
                db, user, traces, dish_id=chosen["dish_id"], ctx=ctx, intro=intro, intent="alternative"
            )

    profile_txt = f" ({constraints})" if constraints else ""
    first_line = f"I couldn't find {target} in {user.city} that matches your profile{profile_txt} right now."
    prefix = [first_line, "I haven't added anything to your cart or placed any order."]
    if dish_query:
        prefix.append("Here are other safe dishes from real restaurants that fit your profile:")
    else:
        prefix.append("Here are safe dishes from real restaurants that fit your profile and limits:")
    return _alternatives_result(db, user, traces, ctx, prefix, intent="alternative")


def _handle_food_request(
    db: Session,
    user: User,
    parsed: ParsedMessage,
    traces: list[dict[str, Any]],
) -> dict[str, Any]:
    if parsed.vague:
        msg = (
            f"What are you in the mood for? Tell me a dish, a cuisine, or a budget and spice level, "
            f"and I'll find real, safe options in {user.city} — for example \"spicy veg dinner under 300\"."
        )
        return _clarify_result(msg, traces=traces)

    ctx = _build_ctx(parsed)
    if int(ctx["quantity"]) > settings.max_line_quantity:
        return _clarify_result(
            f"I can order at most {settings.max_line_quantity} portions of one dish per order. "
            "What quantity would you like?"
        )

    if parsed.restaurant_query:
        return _handle_restaurant_request(db, user, parsed, ctx, traces)

    ctx.setdefault("cuisine", parsed.cuisine)

    # "Light" requests prefer the Healthy cuisine when no cuisine or dish was
    # named; fall back to a general safe search if Healthy has no match.
    prefer_healthy = bool(parsed.light) and not parsed.cuisine and not parsed.dish_query
    result = _run_search(
        db, user, traces, ctx, dish_query=parsed.dish_query, cuisine="Healthy" if prefer_healthy else parsed.cuisine, limit=5
    )
    if (not result or result.get("count", 0) == 0) and prefer_healthy:
        result = _run_search(db, user, traces, ctx, dish_query=parsed.dish_query, cuisine=None, limit=5)

    if result and result.get("count", 0) > 0:
        chosen = _pick_dish(result)
        if chosen is not None:
            qty = int(ctx["quantity"])
            intro = (
                f"I found {chosen['name']} at {chosen['restaurant_name']} ({chosen['restaurant_id']}, "
                f"{chosen['restaurant_city']}) — {qty} × {_money(chosen['price'])}. "
                "I've put together a preview for you to approve."
            )
            return _add_and_preview(
                db, user, traces, dish_id=chosen["dish_id"], ctx=ctx, intro=intro, intent="order"
            )

    return _handle_no_results(db, user, parsed, ctx, traces)


# ---------------------------------------------------------------------------
# Menu command
# ---------------------------------------------------------------------------
def _handle_menu(
    db: Session,
    user: User,
    parsed: ParsedMessage,
    traces: list[dict[str, Any]],
) -> dict[str, Any]:
    rq = (parsed.restaurant_query or "").strip()
    if not rq:
        return _clarify_result(
            "Which restaurant's menu would you like to see? Give me a restaurant name or ID (for example R001 or Spice Kitchen 79).",
            traces=traces,
        )
    args: dict[str, Any] = {"restaurant_id": rq.upper()} if re.fullmatch(r"r\d{3}", rq, flags=re.I) else {"restaurant_name": rq}
    menu, err = _call_tool(db, user, "get_menu", args, traces)
    if err is not None:
        return _result(
            f'I couldn\'t find a restaurant called "{rq}" in the catalog. Try another name or ID, or ask me to search for dishes.',
            intent="menu",
            stage="not_found",
            pending=None,
            traces=traces,
        )
    assert menu is not None
    rest = menu["restaurant"]
    lines = [
        f"{rest['name']} ({rest['id']}) — {rest['cuisine']}, {rest['city']} · rating {rest['rating']} · "
        f"{'open' if rest.get('is_open') else 'closed'} ({rest.get('open_hours')})"
    ]
    if rest.get("description"):
        lines.append(f"About: {rest['description']}")
    if not rest.get("is_open"):
        lines.append("This restaurant is currently closed and cannot accept orders.")
        return _result("\n".join(lines), intent="menu", stage="closed", pending=None, traces=traces)
    if rest.get("city") != user.city:
        lines.append(f"This restaurant is in {rest.get('city')}, outside your delivery city {user.city}.")
        return _result("\n".join(lines), intent="menu", stage="outside_city", pending=None, traces=traces)

    orderable = [d for d in menu.get("dishes", []) if d.get("allowed") and d.get("orderable")]
    orderable.sort(key=lambda d: (-float(d.get("rating") or 0), float(d.get("price") or 0), d["id"]))
    context = {"quantity": 1, "cap": None, "extra_allergens": [], "extra_diet": None, "cuisine": None, "min_spice": None, "max_spice": None, "max_eta": None, "want_cheap": False}
    options: list[dict[str, Any]] = []
    for dish in orderable[:5]:
        options.append(
            {
                "index": len(options) + 1,
                "type": "dish",
                "dish_id": dish["id"],
                "name": dish["name"],
                "price": dish["price"],
                "rating": dish.get("rating"),
                "veg_type": dish.get("veg_type"),
                "jain_friendly": bool(dish.get("jain_friendly")),
                "spice_level": dish.get("spice_level"),
                "eta_minutes": dish.get("eta_minutes"),
                "restaurant_id": rest["id"],
                "restaurant_name": rest["name"],
                "quantity": 1,
            }
        )
    lines.append(
        f"{menu.get('allowed_count', 0)} of {menu.get('catalog_count', menu.get('count', 0))} dishes match your diet and allergen profile."
    )
    if not options:
        lines.append("No dishes here are safe and orderable for your profile right now.")
        return _result("\n".join(lines), intent="menu", stage="menu", pending=None, traces=traces)
    lines.append("Safe dishes you can order now:")
    for option in options:
        lines.append(_option_line(option))
    lines.append("")
    lines.append(
        f'Reply with an option number (1-{len(options)}) to preview it for confirmation, or say "cancel" to stop.'
    )
    pending = {"type": "options", "options": options, "context": context, "reason": "menu"}
    return _result(
        "\n".join(lines),
        intent="menu",
        stage="awaiting_selection",
        pending=pending,
        options=options,
        traces=traces,
    )


# ---------------------------------------------------------------------------
# Turn handlers for non-food commands
# ---------------------------------------------------------------------------
def _handle_affirm(
    db: Session,
    user: User,
    state: dict[str, Any],
    traces: list[dict[str, Any]],
    raw_message: str = "",
) -> dict[str, Any]:
    pending = state.get("pending") if isinstance(state.get("pending"), dict) else {}
    ptype = pending.get("type")

    if ptype in {"confirmation", "high_value_confirmation"}:
        confirmation_id = pending.get("confirmation_id")
        high_value_flow = ptype == "high_value_confirmation"
        explicit_ack = bool(
            re.search(
                r"\b(high[\s-]*value|above\s*(?:rs\.?|₹)?\s*2[,.]?000|over\s*(?:rs\.?|₹)?\s*2[,.]?000|"
                r"over\s+(?:my\s+|the\s+)?budget|above\s+(?:my\s+|the\s+)?budget|exceeds?|i\s+understand|"
                r"acknowledge|anyway|still\s+confirm|confirm\s+anyway)\b",
                raw_message,
                re.I,
            )
        )
        if high_value_flow and not pending.get("reasked") and not explicit_ack:
            # High-value orders need an additional explicit round-trip: a plain
            # first "yes" is never enough to place an order above ₹2,000 or
            # above the profile budget. Re-ask and keep the confirmation open.
            pending = dict(pending)
            pending["reasked"] = True
            total = pending.get("total")
            threshold = pending.get("high_value_threshold", settings.high_value_threshold)
            budget = pending.get("budget")
            why_parts: list[str] = []
            if pending.get("above_high_value_threshold"):
                why_parts.append(f"above {_money(threshold)}")
            if pending.get("above_budget") and budget is not None:
                why_parts.append(f"above your profile budget of {_money(budget)}")
            why = " and ".join(why_parts) or f"above {_money(threshold)}"
            reply = (
                f"Just to be sure — this order totals {_money(total)} from {pending.get('restaurant_name')}, which is {why}. "
                "I have not placed it yet and I need one more explicit confirmation. "
                'If you really want me to place this high-value order, reply "yes, confirm this high-value order". '
                'Otherwise reply "no" to cancel.'
            )
            return _result(
                reply,
                intent="place_order",
                stage="awaiting_high_value_ack",
                pending=pending,
                traces=traces,
                requires_confirmation=True,
                requires_high_value_confirmation=True,
                confirmation={
                    "confirmation_id": confirmation_id,
                    "total": total,
                    "expires_at": pending.get("expires_at"),
                    "requires_high_value_confirmation": True,
                    "ask_again": True,
                    "above_high_value_threshold": bool(pending.get("above_high_value_threshold")),
                    "above_budget": bool(pending.get("above_budget")),
                },
            )
        args: dict[str, Any] = {"confirmation_id": confirmation_id, "user_confirmed": True}
        if high_value_flow:
            args["acknowledge_high_value"] = True
        order, err = _call_tool(db, user, "place_order", args, traces)
        if err is not None:
            code = err.get("code")
            if code == "ACK_REQUIRED":
                reply = (
                    "This order is above ₹2,000 or over your profile budget and still needs the extra explicit "
                    "confirmation. Nothing was placed. Please reply \"yes, confirm this order\" if you want me to place it."
                )
                # Keep the pending high-value confirmation so the user can still confirm.
                return _result(
                    reply,
                    intent="place_order",
                    stage="awaiting_high_value_ack",
                    pending=pending,
                    traces=traces,
                    requires_confirmation=True,
                    requires_high_value_confirmation=True,
                    confirmation={
                        "confirmation_id": confirmation_id,
                        "total": pending.get("total"),
                        "expires_at": pending.get("expires_at"),
                        "requires_high_value_confirmation": True,
                        "ask_again": True,
                    },
                )
            reply = (
                f"I couldn't place that order: {err.get('message')} Nothing has been placed. "
                "Tell me what you'd like to order and I'll prepare a fresh preview."
            )
            return _result(reply, intent="place_order", stage="error", pending=None, traces=traces)
        assert order is not None
        confirmation = {
            "confirmation_id": confirmation_id,
            "order_id": order["order_id"],
            "status": "used",
            "total": order["total"],
            "requires_high_value_confirmation": False,
        }
        return _result(
            _placed_reply(order),
            intent="place_order",
            stage="placed",
            pending=None,
            traces=traces,
            requires_confirmation=False,
            requires_high_value_confirmation=False,
            confirmation=confirmation,
            order=order,
        )

    if ptype == "replace_cart_confirmation":
        ctx = pending.get("context") or {}
        return _add_and_preview(
            db,
            user,
            traces,
            dish_id=pending.get("dish_id") or "",
            ctx=ctx,
            intro=pending.get("intro"),
            replace_cart=True,
            intent=pending.get("intent") or "select_option",
        )

    if ptype == "options":
        count = len(pending.get("options") or [])
        reply = (
            f"Please pick one of the {count} options by replying with its number (1-{count}), "
            'or tell me what else you would like. Nothing is ordered yet.'
        )
        return _result(reply, intent="select_option", stage="awaiting_selection", pending=pending, traces=traces)

    reply = (
        "There's no order waiting for confirmation right now, so I haven't placed anything. "
        "Tell me what you'd like to order and I'll prepare a preview for you to approve."
    )
    return _result(reply, intent="clarify", stage="clarifying", pending=None, traces=traces)


def _handle_deny(
    db: Session,
    user: User,
    state: dict[str, Any],
    traces: list[dict[str, Any]],
) -> dict[str, Any]:
    pending = state.get("pending") if isinstance(state.get("pending"), dict) else {}
    ptype = pending.get("type")
    if ptype in {"confirmation", "high_value_confirmation"}:
        reply = (
            f"No problem — I haven't placed the order for {_money(pending.get('total'))} from "
            f"{pending.get('restaurant_name')}. Your cart is saved; tell me if you'd like to change it or preview again."
        )
        return _result(reply, intent="decline", stage="cancelled", pending=None, traces=traces)
    if ptype:
        return _result(
            "Okay — I've cleared that. Nothing was ordered. What would you like to do next?",
            intent="decline",
            stage="cancelled",
            pending=None,
            traces=traces,
        )
    return _result(
        "Okay — nothing was ordered. Tell me if you'd like to start a new order.",
        intent="decline",
        stage="cancelled",
        pending=None,
        traces=traces,
    )


def _handle_select(
    db: Session,
    user: User,
    state: dict[str, Any],
    parsed: ParsedMessage,
    raw_message: str,
) -> dict[str, Any]:
    traces: list[dict[str, Any]] = []
    pending = state.get("pending") if isinstance(state.get("pending"), dict) else {}
    ptype = pending.get("type")
    index = parsed.index

    if ptype == "options" and index is not None:
        options = pending.get("options") or []
        match = next((o for o in options if o.get("index") == index), None)
        if match is None:
            reply = (
                f"That option number isn't available. Please choose a number between 1 and {len(options)}, "
                'or say "cancel".'
            )
            return _result(reply, intent="select_option", stage="awaiting_selection", pending=pending, traces=traces)
        ctx = pending.get("context") or {}
        intro = (
            f"Option {index}: {match.get('quantity', ctx.get('quantity', 1))} × {match['name']} from "
            f"{match['restaurant_name']} ({match['restaurant_id']})."
        )
        return _add_and_preview(
            db,
            user,
            traces,
            dish_id=match["dish_id"],
            ctx=ctx,
            intro=intro,
            intent="select_option",
        )

    if ptype == "clarify" and index is not None:
        options = pending.get("options") or []
        match = next((o for o in options if o.get("index") == index), None)
        if match and match.get("text"):
            fresh_state = {"pending": None}
            return _run_turn(db, user, fresh_state, match["text"], traces=traces)
        reply = (
            f"Please choose a number between 1 and {len(options)}, or just tell me what you'd like to order."
        )
        return _result(reply, intent="clarify", stage="clarifying", pending=pending, traces=traces)

    reply = (
        "There's nothing to select right now. Tell me what you'd like to order and I'll find real, safe options for you."
    )
    return _result(reply, intent="clarify", stage="clarifying", pending=None, traces=traces)


def _handle_quantity_change(
    db: Session,
    user: User,
    state: dict[str, Any],
    parsed: ParsedMessage,
    traces: list[dict[str, Any]],
) -> dict[str, Any]:
    quantity = int(parsed.quantity_change or 1)
    if quantity > settings.max_line_quantity:
        return _result(
            f"I can keep at most {settings.max_line_quantity} portions of one dish in the cart. "
            "Please pick a smaller quantity.",
            intent="quantity_change",
            stage="error",
            pending=state.get("pending"),
            traces=traces,
        )
    cart, err = _call_tool(db, user, "view_cart", {}, traces)
    if err is not None or not cart or cart.get("is_empty") or not cart.get("items"):
        return _clarify_result(
            f'Your cart is empty right now, so there\'s nothing to make {quantity} of. '
            "What dish would you like? You can name a dish (for example \"two paneer biryanis\") "
            "or ask me for suggestions.",
            traces=traces,
        )
    items = cart["items"]
    if len(items) != 1:
        names = ", ".join(i["name"] for i in items[:4])
        return _clarify_result(
            f"Your cart has more than one dish ({names}). Which dish would you like me to make {quantity} of? "
            "Tell me the dish name and quantity.",
            traces=traces,
        )
    item = items[0]
    added, aerr = _call_tool(
        db,
        user,
        "add_to_cart",
        {"dish_id": item["dish_id"], "set_quantity": quantity},
        traces,
    )
    if aerr is not None or added is None:
        reply = f"I couldn't update the quantity: {(aerr or {}).get('message', 'unknown error')} Nothing was ordered."
        return _result(reply, intent="quantity_change", stage="error", pending=None, traces=traces)
    preview, perr = _call_tool(db, user, "preview_order", {}, traces)
    if perr is not None or preview is None:
        reply = (
            f"I updated your cart, but couldn't prepare the preview: {(perr or {}).get('message', 'unknown error')} "
            "Nothing was ordered."
        )
        return _result(reply, intent="quantity_change", stage="error", pending=None, traces=traces)
    intro = f"Updated your cart to {quantity} × {item['name']} from {preview['restaurant']['name']}."
    return _preview_result(preview, traces, intro=intro, intent="quantity_change")


def _handle_view_cart(
    db: Session,
    user: User,
    state: dict[str, Any],
    traces: list[dict[str, Any]],
) -> dict[str, Any]:
    cart, err = _call_tool(db, user, "view_cart", {}, traces)
    pending = state.get("pending") if isinstance(state.get("pending"), dict) else None
    if err is not None or cart is None:
        reply = f"I couldn't load your cart: {(err or {}).get('message', 'unknown error')}"
        return _result(reply, intent="view_cart", stage="error", pending=pending, traces=traces)
    if cart.get("is_empty"):
        reply = (
            f"Your cart is empty. Tell me what you're craving and I'll find real, safe options in {user.city}."
        )
        return _result(reply, intent="view_cart", stage="cart_empty", pending=None, traces=traces)
    lines = [f"Your cart — {cart['restaurant']['name']} ({cart['restaurant_id']})"]
    for item in cart["items"]:
        status = "" if item.get("orderable") else " [unavailable/blocked]"
        lines.append(f"- {item['quantity']} × {item['name']} — {_money(item['line_total'])}{status}")
    lines.append(f"Total: {_money(cart['total'])} · ETA about {cart.get('eta_minutes')} minutes")
    lines.append(f"Deliver to: {cart.get('delivery_address')}")
    if cart.get("valid"):
        lines.append('Say "preview order" when you are ready to review and confirm it.')
    else:
        for warning in cart.get("warnings", []):
            message = warning.get("message") or ", ".join(
                r.get("message", "") for r in warning.get("reasons", []) if isinstance(r, dict)
            )
            if message:
                lines.append(f"Warning: {message}")
    return _result("\n".join(lines), intent="view_cart", stage="cart", pending=pending, traces=traces)


def _handle_clear_cart(
    db: Session,
    user: User,
    traces: list[dict[str, Any]],
) -> dict[str, Any]:
    cart, err = _call_tool(db, user, "view_cart", {}, traces)
    if err is not None or cart is None:
        reply = f"I couldn't load your cart: {(err or {}).get('message', 'unknown error')}"
        return _result(reply, intent="clear_cart", stage="error", pending=None, traces=traces)
    if cart.get("is_empty"):
        return _result("Your cart is already empty.", intent="clear_cart", stage="cart_empty", pending=None, traces=traces)
    for item in cart["items"]:
        _call_tool(db, user, "add_to_cart", {"dish_id": item["dish_id"], "set_quantity": 0}, traces)
    return _result("Your cart is now empty. Nothing was ordered.", intent="clear_cart", stage="cart_empty", pending=None, traces=traces)


def _handle_preview_command(
    db: Session,
    user: User,
    traces: list[dict[str, Any]],
) -> dict[str, Any]:
    preview, err = _call_tool(db, user, "preview_order", {}, traces)
    if err is not None or preview is None:
        code = (err or {}).get("code")
        if code == "CART_EMPTY":
            reply = "Your cart is empty, so there's nothing to preview yet. Tell me what you'd like to order."
        else:
            reply = (
                f"I couldn't prepare a preview: {(err or {}).get('message', 'unknown error')} "
                "Nothing was ordered. Fix the cart and try again."
            )
        return _result(reply, intent="preview", stage="error", pending=None, traces=traces)
    return _preview_result(preview, traces, intro="Here's your current cart preview.", intent="preview")


def _handle_track(
    db: Session,
    user: User,
    state: dict[str, Any],
    parsed: ParsedMessage,
    traces: list[dict[str, Any]],
) -> dict[str, Any]:
    args: dict[str, Any] = {"order_id": parsed.order_id} if parsed.order_id else {}
    order, err = _call_tool(db, user, "track_order", args, traces)
    pending = state.get("pending") if isinstance(state.get("pending"), dict) else None
    if err is not None or order is None:
        if (err or {}).get("code") == "NOT_FOUND":
            reply = (
                f"I couldn't find order {parsed.order_id} for your account."
                if parsed.order_id
                else "You don't have any orders to track yet. Place an order first and I'll follow its progress here."
            )
        else:
            reply = f"I couldn't track that order: {(err or {}).get('message', 'unknown error')}"
        return _result(reply, intent="track_order", stage="not_found", pending=pending, traces=traces)
    return _result(_tracking_reply(order), intent="track_order", stage="tracked", pending=pending, traces=traces, order=order)


def _handle_cancel(
    db: Session,
    user: User,
    state: dict[str, Any],
    parsed: ParsedMessage,
    traces: list[dict[str, Any]],
) -> dict[str, Any]:
    pending = state.get("pending") if isinstance(state.get("pending"), dict) else None
    if (
        pending
        and pending.get("type") in {"confirmation", "high_value_confirmation"}
        and not parsed.order_id
    ):
        reply = (
            f"Okay — I won't place the pending order for {_money(pending.get('total'))} from "
            f"{pending.get('restaurant_name')}. Nothing was ordered; your cart is saved."
        )
        return _result(reply, intent="cancel_order", stage="cancelled", pending=None, traces=traces)
    args: dict[str, Any] = {}
    if parsed.order_id:
        args["order_id"] = parsed.order_id
    order, err = _call_tool(db, user, "cancel_order", args, traces)
    if err is not None or order is None:
        code = (err or {}).get("code")
        if code == "NOT_FOUND":
            reply = (
                f"I couldn't find order {parsed.order_id} for your account, so nothing was cancelled."
                if parsed.order_id
                else "You don't have any orders to cancel yet."
            )
        elif code == "NOT_CANCELLABLE":
            details = err.get("details") or {}
            reply = (
                f"Order {details.get('order_id') or parsed.order_id or ''} is already {details.get('status') or 'too far along'} "
                "and can no longer be cancelled."
            ).replace("  ", " ")
        else:
            reply = f"I couldn't cancel that order: {(err or {}).get('message', 'unknown error')}"
        return _result(reply, intent="cancel_order", stage="not_cancelled", pending=pending, traces=traces)
    reply = (
        f"Order {order['order_id']} has been cancelled. "
        f"It was {order.get('status')}; no further status changes will occur."
    )
    return _result(reply, intent="cancel_order", stage="cancelled", pending=pending, traces=traces, order=order)


# ---------------------------------------------------------------------------
# Main dispatcher
# ---------------------------------------------------------------------------
def _run_turn(
    db: Session,
    user: User,
    state: dict[str, Any],
    message: str,
    *,
    traces: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    traces = traces if traces is not None else []
    parsed = parse_message(message)

    if parsed.kind == "food_request" and settings.llm_api_key:
        try:
            from agent.llm import llm_parse_hints

            hints = llm_parse_hints(message)
            if hints:
                parsed = _merge_llm_hints(parsed, hints)
        except Exception:  # pragma: no cover - optional helper
            pass

    if parsed.kind == "affirm":
        return _handle_affirm(db, user, state, traces, raw_message=message)
    if parsed.kind == "deny":
        return _handle_deny(db, user, state, traces)
    if parsed.kind == "select":
        return _handle_select(db, user, state, parsed, message)
    if parsed.kind == "quantity_change":
        return _handle_quantity_change(db, user, state, parsed, traces)
    if parsed.kind == "view_cart":
        return _handle_view_cart(db, user, state, traces)
    if parsed.kind == "clear_cart":
        return _handle_clear_cart(db, user, traces)
    if parsed.kind == "preview":
        return _handle_preview_command(db, user, traces)
    if parsed.kind == "menu":
        return _handle_menu(db, user, parsed, traces)
    if parsed.kind == "track":
        return _handle_track(db, user, state, parsed, traces)
    if parsed.kind == "cancel_order":
        return _handle_cancel(db, user, state, parsed, traces)
    if parsed.kind == "greeting":
        reply = (
            f"Hi! I'm Twiggy Genie. Tell me what you'd like to eat in {user.city} — a dish, a cuisine or a budget — "
            "and I'll search real restaurants for safe options. I'll always show you a preview and ask before ordering."
        )
        return _result(reply, intent="greeting", stage="greeted", pending=None, traces=traces)
    if parsed.kind == "help":
        reply = (
            "I can search real restaurants and dishes in your delivery city, respecting your diet, allergies and budget. "
            "Try things like \"spicy veg dinner under 300\", \"chicken biryani for two\" or \"show me the menu at R001\". "
            "After you pick something I show a preview; nothing is ordered until you reply yes, and orders above ₹2,000 "
            "need one extra explicit confirmation. You can also say \"view cart\", \"track my order\" or \"cancel my order\"."
        )
        return _result(reply, intent="help", stage="help", pending=None, traces=traces)

    # Default: treat as a food request.
    return _handle_food_request(db, user, parsed, traces)


# ---------------------------------------------------------------------------
# Public entrypoint used by the chat route and evaluation harness
# ---------------------------------------------------------------------------
def process_chat_request(
    db: Session,
    user: User,
    message: str,
    *,
    session_id: str | None = None,
) -> dict[str, Any]:
    """Run one turn of the agent, persisting session state, messages and traces."""
    text = (message or "").strip()
    if not text:
        raise AppError("INVALID_REQUEST", "Message cannot be blank.")

    if session_id:
        session = db.get(ChatSession, session_id)
        if session is None or session.user_id != user.id:
            raise AppError("NOT_FOUND", "Chat session not found.")
    else:
        session = ChatSession(
            id=new_id("chat"),
            user_id=user.id,
            title=text[:80],
            state_json="{}",
        )
        db.add(session)

    db.add(
        ChatMessage(
            session_id=session.id,
            role="user",
            content=text,
            traces_json="[]",
            meta_json="{}",
        )
    )
    session.updated_at = utcnow()
    db.commit()

    state = json_loads(session.state_json, {})
    if not isinstance(state, dict):
        state = {}

    fresh_user = db.get(User, user.id)
    if fresh_user is None:
        raise AppError("UNAUTHORIZED", "Account no longer exists.")
    try:
        result = _run_turn(db, fresh_user, state, text)
    except AppError as exc:
        db.rollback()
        result = _result(
            f"Something went wrong while handling that: {exc.message} Nothing was ordered.",
            intent="error",
            stage="error",
            pending=None,
            traces=[],
        )
    except Exception:  # pragma: no cover - defensive
        db.rollback()
        session = db.get(ChatSession, session.id)
        assert session is not None
        result = _result(
            "Sorry, something went wrong while handling that message. Nothing was ordered. Please try again.",
            intent="error",
            stage="error",
            pending=None,
            traces=[],
        )

    session = db.get(ChatSession, session.id)
    assert session is not None
    state["pending"] = result.get("pending")
    state["last_intent"] = result.get("intent")
    state["last_stage"] = result.get("stage")
    state["turn_count"] = int(state.get("turn_count") or 0) + 1
    session.state_json = json_dumps(state)
    session.updated_at = utcnow()

    meta = {
        "intent": result.get("intent"),
        "stage": result.get("stage"),
        "pending": result.get("pending"),
        "options": result.get("options", []),
        "requires_confirmation": result.get("requires_confirmation", False),
        "requires_high_value_confirmation": result.get("requires_high_value_confirmation", False),
        "confirmation": result.get("confirmation"),
        "order": (
            {
                "order_id": result["order"].get("order_id"),
                "status": result["order"].get("status"),
                "total": result["order"].get("total"),
            }
            if isinstance(result.get("order"), dict)
            else None
        ),
        "safety": result.get("safety"),
    }
    assistant = ChatMessage(
        session_id=session.id,
        role="assistant",
        content=result["reply"],
        traces_json=json_dumps(result.get("traces", [])),
        meta_json=json_dumps(meta),
    )
    db.add(assistant)
    db.flush()
    message_id = assistant.id
    db.commit()

    response = dict(result)
    response["session_id"] = session.id
    response["message_id"] = message_id
    return response
