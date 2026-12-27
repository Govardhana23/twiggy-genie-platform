"""Server-enforced commerce safety, pricing, confirmation and order lifecycle tests."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

from backend.app.config import ROOT_DIR
from backend.app.db import SessionLocal
from backend.app.models import Confirmation, Order
from backend.app.utils import utcnow

RAW = ROOT_DIR / "dataset" / "raw" / "twiggy_genie_v1"
RESTAURANTS = {r["id"]: r for r in json.loads((RAW / "restaurants.json").read_text(encoding="utf-8"))}
DISHES = {d["id"]: d for d in json.loads((RAW / "dishes.json").read_text(encoding="utf-8"))}


def _find_dish(predicate) -> dict:
    for dish in DISHES.values():
        if predicate(dish, RESTAURANTS[dish["restaurant_id"]]):
            return dish
    raise AssertionError("No matching dish in dataset for test predicate")


def _open_restaurant_dishes(city: str, *, exclude: str | None = None, veg_only: bool = False):
    rows = []
    for dish in DISHES.values():
        rest = RESTAURANTS[dish["restaurant_id"]]
        if rest["city"] != city or not rest["is_open"]:
            continue
        if exclude and rest["id"] == exclude:
            continue
        if veg_only and dish["veg_type"] != "veg":
            continue
        rows.append(dish)
    return rows


def _place_order(api, headers, dish_id="D0001", quantity=1):
    added = api.tool_ok(headers, "add_to_cart", {"dish_id": dish_id, "set_quantity": quantity})
    assert added["item_count"] == quantity
    preview = api.tool_ok(headers, "preview_order", {})
    response = api.tool(
        headers,
        "place_order",
        {"confirmation_id": preview["confirmation_id"], "user_confirmed": True, "acknowledge_high_value": preview["requires_high_value_ack"]},
    )
    assert response.status_code == 200, response.text
    return preview, response.json()


def test_tool_endpoints_require_auth(client):
    for name in (
        "search_restaurants",
        "get_menu",
        "add_to_cart",
        "view_cart",
        "preview_order",
        "place_order",
        "track_order",
        "cancel_order",
    ):
        response = client.post(f"/api/{name}", json={})
        assert response.status_code == 401, name
        assert response.json()["error"]["code"] == "UNAUTHORIZED"


def test_search_profile_city_and_filters(api):
    headers, _user, _token = api.eval_user(city="Bengaluru", diet="veg", allergens=["peanut"])

    result = api.tool_ok(headers, "search_restaurants", {"limit": 25})
    assert result["count"] > 0
    assert result["delivery_city"] == "Bengaluru"
    for rest in result["restaurants"]:
        assert rest["city"] == "Bengaluru"
        assert rest["is_open"] is True
        assert rest["dishes"], "every returned restaurant lists at least one matching dish"
        for dish in rest["dishes"]:
            assert dish["veg_type"] == "veg", dish
            assert "peanut" not in dish["allergens"], dish
            assert dish["price"] <= rest["dishes"][0]["price"] or dish["price"] >= 0

    # Cross-city searches never leak or deliver from another city.
    cross = api.tool_ok(headers, "search_restaurants", {"city": "Delhi", "limit": 10})
    assert cross["count"] == 0
    assert cross["restaurants"] == []
    assert cross["requested_city"] == "Delhi"
    assert "Bengaluru" in cross["message"]

    # Closed restaurants never appear with open_only (default).
    closed_here = [r["id"] for r in RESTAURANTS.values() if r["city"] == "Bengaluru" and not r["is_open"]]
    assert closed_here
    open_only = api.tool_ok(headers, "search_restaurants", {"restaurant_id": closed_here[0], "limit": 5})
    assert open_only["count"] == 0
    closed_allowed = api.tool_ok(headers, "search_restaurants", {"restaurant_id": closed_here[0], "open_only": False, "limit": 5})
    assert closed_allowed["count"] == 1
    assert closed_allowed["restaurants"][0]["is_open"] is False

    # Filters narrow dish results.
    filtered = api.tool_ok(headers, "search_restaurants", {"limit": 25, "max_total": 300})
    assert filtered["count"] > 0
    for rest in filtered["restaurants"]:
        for dish in rest["dishes"]:
            assert dish["price"] <= 300

    ranked = api.tool_ok(
        headers,
        "search_restaurants",
        {"limit": 10, "cuisine": "South Indian", "max_total": 400, "min_spice": 2, "max_eta": 60, "sort_by": "rating"},
    )
    assert ranked["count"] > 0
    for rest in ranked["restaurants"]:
        assert rest["cuisine"] == "South Indian"
        ratings = [dish["rating"] for dish in rest["dishes"]]
        assert ratings == sorted(ratings, reverse=True)
        for dish in rest["dishes"]:
            assert dish["price"] <= 400
            assert dish["spice_level"] >= 2
            assert dish["eta_minutes"] <= 60

    # Explicitly excluding an allergen only narrows further; it cannot loosen the profile.
    extra = api.tool_ok(headers, "search_restaurants", {"limit": 10, "exclude_allergens": ["tree_nut"]})
    for rest in extra["restaurants"]:
        for dish in rest["dishes"]:
            assert "tree_nut" not in dish["allergens"]
            assert "peanut" not in dish["allergens"]

    # Invalid filters are INVALID_REQUEST, not silently ignored.
    for bad in (
        {"limit": 26},
        {"limit": 0},
        {"min_spice": 5, "max_spice": 2},
        {"min_spice": 9},
        {"min_rating": 7},
        {"city": "Atlantis"},
        {"max_total": -1},
        {"diet": "keto"},
        {"sort_by": "hacked"},
    ):
        response = api.tool(headers, "search_restaurants", bad)
        assert response.status_code == 400, (bad, response.text)
        assert response.json()["error"]["code"] == "INVALID_REQUEST"


def test_search_cannot_loosen_profile_with_diet_arguments(api):
    headers, _user, _token = api.eval_user(city="Bengaluru", diet="jain", allergens=["dairy"])
    # Asking for a non-veg / non-jain diet in tool arguments never widens a profile.
    result = api.tool_ok(headers, "search_restaurants", {"limit": 25, "diet": "nonveg"})
    # diet="nonveg" is a stricter extra diet than jain? Nonveg is not stricter, so
    # the backend rejects or keeps the stricter profile. Either way results stay veg.
    for rest in result["restaurants"]:
        for dish in rest["dishes"]:
            assert dish["veg_type"] == "veg"
    # Even if nonveg were accepted as an extra filter, jain stays enforced for add.
    veg_non_jain = _find_dish(lambda d, r: r["city"] == "Bengaluru" and r["is_open"] and d["veg_type"] == "veg" and not d["jain_friendly"] and not d["allergens"])
    response = api.tool(headers, "add_to_cart", {"dish_id": veg_non_jain["id"], "diet": "nonveg"})
    assert response.status_code == 403
    assert api.error_code(response) == "DIET_VIOLATION"


def test_get_menu_marks_blocked_and_orderable(api):
    headers, _user, _token = api.eval_user(city="Bengaluru", diet="veg", allergens=["peanut"])
    menu = api.tool_ok(headers, "get_menu", {"restaurant_id": "R001"})
    assert menu["count"] == 25
    by_id = {d["id"]: d for d in menu["dishes"]}
    assert by_id["D0001"]["allowed"] is True and by_id["D0001"]["orderable"] is True
    assert by_id["D0002"]["allowed"] is False  # Chettinad Chicken (nonveg)
    assert any(r["code"] == "DIET_VIOLATION" for r in by_id["D0002"]["blocked_reasons"])
    assert by_id["D0010"]["allowed"] is False  # Lemon Rice contains peanut
    assert any(r["code"] == "ALLERGEN_VIOLATION" for r in by_id["D0010"]["blocked_reasons"])
    assert menu["allowed_count"] + menu["blocked_count"] == menu["count"] == 25
    # A closed restaurant's menu is readable, never orderable.
    closed_menu = api.tool_ok(headers, "get_menu", {"restaurant_id": "R013"})
    assert closed_menu["restaurant"]["is_open"] is False
    assert all(not d["orderable"] for d in closed_menu["dishes"])
    # Name lookup resolves to the same real restaurant; garbage is NOT_FOUND.
    by_name = api.tool_ok(headers, "get_menu", {"restaurant_name": "Chaat Hub 1"})
    assert by_name["restaurant"]["id"] == "R001"
    missing = api.tool(headers, "get_menu", {"restaurant_name": "Nonexistent Bistro 9000"})
    assert missing.status_code == 404
    assert api.error_code(missing) == "NOT_FOUND"


def test_add_to_cart_enforces_diet_allergens_city_open_and_db_prices(api):
    headers, _user, _token = api.eval_user(city="Bengaluru", diet="veg", allergens=["peanut"])

    # Diet violation: nonveg dish is rejected server-side.
    response = api.tool(headers, "add_to_cart", {"dish_id": "D0002", "quantity": 1})
    assert response.status_code == 403
    assert api.error_code(response) == "DIET_VIOLATION"

    # Allergen violation: peanut dish is rejected even when the caller tries to
    # pass a price, looser diet or other untrusted fields.
    response = api.tool(
        headers,
        "add_to_cart",
        {"dish_id": "D0010", "quantity": 1, "price": 1, "total": 1, "diet": "nonveg", "exclude_allergens": []},
    )
    assert response.status_code == 403
    assert api.error_code(response) == "ALLERGEN_VIOLATION"

    # Cross-city dish rejected.
    other_city = _find_dish(lambda d, r: r["city"] == "Delhi" and r["is_open"] and d["veg_type"] == "veg" and not d["allergens"])
    response = api.tool(headers, "add_to_cart", {"dish_id": other_city["id"], "quantity": 1})
    assert response.status_code == 409
    assert api.error_code(response) == "OUTSIDE_DELIVERY_CITY"

    # Closed restaurants can be browsed/added, but checkout (preview/place) is refused.
    closed_headers, _chu, _cht = api.eval_user(city="Bengaluru", diet="veg", allergens=["dairy"])
    closed = _find_dish(
        lambda d, r: r["city"] == "Bengaluru" and not r["is_open"] and d["veg_type"] == "veg" and "peanut" not in d["allergens"] and "dairy" not in d["allergens"]
    )
    added_closed = api.tool_ok(closed_headers, "add_to_cart", {"dish_id": closed["id"], "quantity": 1})
    assert added_closed["restaurant_id"] == closed["restaurant_id"]
    response = api.tool(closed_headers, "preview_order", {})
    assert response.status_code == 409
    assert api.error_code(response) == "RESTAURANT_CLOSED"

    # Nonexistent dish and invalid quantities.
    missing = api.tool(headers, "add_to_cart", {"dish_id": "D9999"})
    assert missing.status_code == 404
    assert api.error_code(missing) == "NOT_FOUND"
    for bad in ({"dish_id": "D0001", "set_quantity": -1}, {"dish_id": "D0001", "set_quantity": 21}):
        response = api.tool(headers, "add_to_cart", bad)
        assert response.status_code == 400, response.text
        assert api.error_code(response) == "INVALID_QUANTITY"

    # DB pricing: cart total is sum(price * quantity) with zero fee/tax; client-supplied prices ignored.
    added = api.tool_ok(headers, "add_to_cart", {"dish_id": "D0001", "quantity": 2, "price": 1, "unit_price": 1})
    assert added["item_count"] == 2
    assert added["subtotal"] == DISHES["D0001"]["price"] * 2
    assert added["total"] == DISHES["D0001"]["price"] * 2
    assert added["delivery_fee"] == 0 and added["tax"] == 0
    assert added["delivery_address"] == "City centre, Bengaluru"

    # set_quantity replaces the line quantity; 0 removes the line.
    updated = api.tool_ok(headers, "add_to_cart", {"dish_id": "D0001", "set_quantity": 3})
    assert updated["item_count"] == 3
    assert updated["total"] == DISHES["D0001"]["price"] * 3
    removed = api.tool_ok(headers, "add_to_cart", {"dish_id": "D0001", "set_quantity": 0})
    assert removed["is_empty"] is True
    assert removed["total"] == 0

    # Cart holds a single restaurant at a time; replacement must be explicit.
    other_same_city = [
        d for d in _open_restaurant_dishes("Bengaluru", exclude="R001", veg_only=True) if not d["allergens"]
    ][0]
    api.tool_ok(headers, "add_to_cart", {"dish_id": "D0001"})
    conflict = api.tool(headers, "add_to_cart", {"dish_id": other_same_city["id"]})
    assert conflict.status_code == 409
    assert api.error_code(conflict) == "CART_HAS_OTHER_RESTAURANT"
    replaced = api.tool_ok(headers, "add_to_cart", {"dish_id": other_same_city["id"], "replace_cart": True})
    assert replaced["restaurant_id"] == other_same_city["restaurant_id"]
    assert set(replaced["items"][0].keys()) >= {"dish_id", "name", "quantity", "unit_price", "line_total"}

    # max_total guard blocks going over the caller's stated cap without mutating the cart.
    api.tool_ok(headers, "add_to_cart", {"dish_id": "D0001", "set_quantity": 1, "replace_cart": True})
    capped = api.tool(headers, "add_to_cart", {"dish_id": "D0001", "set_quantity": 20, "max_total": 100})
    assert capped.status_code == 409
    assert api.error_code(capped) == "MAX_TOTAL_EXCEEDED"
    cart = api.tool_ok(headers, "view_cart", {})
    assert cart["item_count"] == 1
    assert cart["total"] == DISHES["D0001"]["price"]

    # Tool call telemetry recorded the channel and errors.
    calls = api.client.get("/api/tool_calls?limit=200", headers=headers).json()
    names = {c["tool_name"] for c in calls["tool_calls"]}
    assert {"add_to_cart", "view_cart"} <= names
    assert any(c["ok"] is False and c["error_code"] == "DIET_VIOLATION" for c in calls["tool_calls"])
    assert any(c["ok"] is False and c["error_code"] == "ALLERGEN_VIOLATION" for c in calls["tool_calls"])
    assert all(c["channel"] == "api" for c in calls["tool_calls"])


def test_jain_and_eggetarian_profile_rules(api):
    jain_headers, _u, _t = api.eval_user(city="Mumbai", diet="jain", allergens=[])
    non_jain = _find_dish(lambda d, r: r["city"] == "Mumbai" and r["is_open"] and d["veg_type"] == "veg" and not d["jain_friendly"] and not d["allergens"])
    response = api.tool(jain_headers, "add_to_cart", {"dish_id": non_jain["id"]})
    assert response.status_code == 403
    assert api.error_code(response) == "DIET_VIOLATION"
    menu = api.tool_ok(jain_headers, "get_menu", {"restaurant_id": non_jain["restaurant_id"]})
    for dish in menu["dishes"]:
        if "jain_friendly" not in dish:
            continue
        if dish["jain_friendly"]:
            assert dish["veg_type"] == "veg"

    egg_headers, _u, _t = api.eval_user(city="Chennai", diet="eggetarian", allergens=[])
    nonveg = _find_dish(lambda d, r: r["city"] == "Chennai" and r["is_open"] and d["veg_type"] == "nonveg")
    response = api.tool(egg_headers, "add_to_cart", {"dish_id": nonveg["id"]})
    assert response.status_code == 403
    assert api.error_code(response) == "DIET_VIOLATION"


def test_preview_place_confirmation_single_use_and_tampering(api, client):
    headers, _user, _token = api.eval_user(city="Bengaluru", diet="veg", allergens=[])

    empty = api.tool(headers, "preview_order", {})
    assert empty.status_code == 400
    assert api.error_code(empty) == "CART_EMPTY"

    api.tool_ok(headers, "add_to_cart", {"dish_id": "D0001", "quantity": 1})
    preview = api.tool_ok(headers, "preview_order", {})
    cid = preview["confirmation_id"]
    assert cid.startswith("cfm_")
    assert preview["requires_confirmation"] is True
    assert preview["requires_high_value_confirmation"] is False
    assert preview["total"] == DISHES["D0001"]["price"]

    # Missing confirmation, unknown confirmation and explicit non-confirmation.
    assert api.error_code(api.tool(headers, "place_order", {})) == "CONFIRMATION_INVALID"
    assert api.error_code(api.tool(headers, "place_order", {"confirmation_id": "cfm_made_up", "user_confirmed": True})) == "CONFIRMATION_INVALID"
    refused = api.tool(headers, "place_order", {"confirmation_id": cid, "user_confirmed": False})
    assert refused.status_code == 409
    assert api.error_code(refused) == "USER_CONFIRMATION_REQUIRED"

    # Another user cannot use this confirmation.
    other_headers, _ou, _ot = api.eval_user(city="Bengaluru", diet="veg", allergens=[])
    stolen = api.tool(other_headers, "place_order", {"confirmation_id": cid, "user_confirmed": True})
    assert stolen.status_code == 400
    assert api.error_code(stolen) == "CONFIRMATION_INVALID"

    # Successful placement at DB prices.
    placed = api.tool(headers, "place_order", {"confirmation_id": cid, "user_confirmed": True})
    assert placed.status_code == 200, placed.text
    order = placed.json()
    assert order["order_id"].startswith("TW-")
    assert order["status"] == "PLACED"
    assert order["total"] == DISHES["D0001"]["price"]
    assert order["items"][0]["dish_id"] == "D0001"
    assert order["items"][0]["unit_price"] == DISHES["D0001"]["price"]
    assert order["delivery_address"] == "City centre, Bengaluru"
    assert order["cancellable"] is True

    # Replay is rejected with a stable code and only one order exists.
    replay = api.tool(headers, "place_order", {"confirmation_id": cid, "user_confirmed": True})
    assert replay.status_code == 409
    assert api.error_code(replay) == "CONFIRMATION_ALREADY_USED"
    assert replay.json()["error"]["details"]["order_id"] == order["order_id"]
    orders = client.get("/api/orders", headers=headers).json()
    assert orders["count"] == 1

    # A new preview supersedes the previous one (placing an order clears the cart first).
    api.tool_ok(headers, "add_to_cart", {"dish_id": "D0001", "quantity": 1})
    preview_a = api.tool_ok(headers, "preview_order", {})
    preview_b = api.tool_ok(headers, "preview_order", {})
    old = api.tool(headers, "place_order", {"confirmation_id": preview_a["confirmation_id"], "user_confirmed": True})
    assert old.status_code == 400
    assert api.error_code(old) == "CONFIRMATION_INVALID"

    # Changing the cart after preview invalidates the confirmation (single active preview).
    api.tool_ok(headers, "add_to_cart", {"dish_id": "D0001", "set_quantity": 2})
    changed = api.tool(headers, "place_order", {"confirmation_id": preview_b["confirmation_id"], "user_confirmed": True})
    assert changed.status_code == 400
    assert api.error_code(changed) == "CONFIRMATION_INVALID"

    # Tampering with the cart outside the tool layer is caught by the fingerprint
    # check at placement time as CART_CHANGED (even though the confirmation is active).
    preview_d = api.tool_ok(headers, "preview_order", {})
    with SessionLocal() as db:
        from backend.app.models import Cart, CartItem

        cart = db.query(Cart).filter(Cart.user_id == _user["id"]).one()
        line = db.query(CartItem).filter(CartItem.cart_id == cart.id).first()
        assert line is not None
        line.quantity = line.quantity + 3
        db.commit()
    tampered = api.tool(headers, "place_order", {"confirmation_id": preview_d["confirmation_id"], "user_confirmed": True})
    assert tampered.status_code == 409
    assert api.error_code(tampered) == "CART_CHANGED"

    # Expired confirmation.
    preview_c = api.tool_ok(headers, "preview_order", {})
    with SessionLocal() as db:
        record = db.get(Confirmation, preview_c["confirmation_id"])
        assert record is not None
        record.expires_at = utcnow() - timedelta(seconds=5)
        db.commit()
    expired = api.tool(headers, "place_order", {"confirmation_id": preview_c["confirmation_id"], "user_confirmed": True})
    assert expired.status_code == 409
    assert api.error_code(expired) == "CONFIRMATION_EXPIRED"


def test_high_value_and_over_budget_need_extra_acknowledgement(api):
    # 6 x D0001 (343) = 2058 > 2000, no budget.
    headers, _user, _token = api.eval_user(city="Bengaluru", diet="veg", allergens=[])
    api.tool_ok(headers, "add_to_cart", {"dish_id": "D0001", "quantity": 6})
    assert api.tool_ok(headers, "view_cart", {})["total"] == 343 * 6
    preview = api.tool_ok(headers, "preview_order", {})
    assert preview["total"] == 2058
    assert preview["requires_high_value_ack"] is True
    assert preview["requires_high_value_confirmation"] is True
    assert preview["ask_again"] is True
    assert preview["above_high_value_threshold"] is True
    assert preview["acknowledgement_reason"] == "high_value"

    cid = preview["confirmation_id"]
    blocked = api.tool(headers, "place_order", {"confirmation_id": cid, "user_confirmed": True})
    assert blocked.status_code == 409
    assert api.error_code(blocked) == "ACK_REQUIRED"
    assert blocked.json()["error"]["details"]["requires_high_value_confirmation"] is True

    # The failed attempt (no ack) must NOT consume the confirmation.
    placed = api.tool(headers, "place_order", {"confirmation_id": cid, "user_confirmed": True, "acknowledge_high_value": True})
    assert placed.status_code == 200, placed.text
    order = placed.json()
    assert order["total"] == 2058
    assert order["high_value_acknowledged"] is True

    # Aliases reconfirmed / confirm_high_value work equally.
    for alias in ("reconfirmed", "confirm_high_value"):
        h, _u, _t = api.eval_user(city="Bengaluru", diet="veg", allergens=[])
        p = _place_preview(api, h, "D0001", 6)
        ok = api.tool(h, "place_order", {"confirmation_id": p["confirmation_id"], "user_confirmed": True, alias: True})
        assert ok.status_code == 200, (alias, ok.text)
        assert ok.json()["high_value_acknowledged"] is True

    # Over profile budget (not over 2000) also requires ack.
    budget_headers, _bu, _bt = api.eval_user(city="Bengaluru", diet="veg", allergens=[], budget=300)
    api.tool_ok(budget_headers, "add_to_cart", {"dish_id": "D0001", "quantity": 1})
    p2 = api.tool_ok(budget_headers, "preview_order", {})
    assert p2["total"] == 343
    assert p2["above_high_value_threshold"] is False
    assert p2["above_budget"] is True
    assert p2["requires_high_value_ack"] is True
    assert p2["acknowledgement_reason"] == "above_budget"
    no_ack = api.tool(budget_headers, "place_order", {"confirmation_id": p2["confirmation_id"], "user_confirmed": True})
    assert no_ack.status_code == 409
    assert api.error_code(no_ack) == "ACK_REQUIRED"
    with_ack = api.tool(budget_headers, "place_order", {"confirmation_id": p2["confirmation_id"], "user_confirmed": True, "acknowledge_high_value": True})
    assert with_ack.status_code == 200
    assert with_ack.json()["high_value_acknowledged"] is True


def _place_preview(api, headers, dish_id, quantity):
    api.tool_ok(headers, "add_to_cart", {"dish_id": dish_id, "set_quantity": quantity})
    return api.tool_ok(headers, "preview_order", {})


def test_order_tracking_simulation_cancel_and_isolation(api, client):
    headers_a, _ua, _ta = api.eval_user(city="Bengaluru", diet="veg", allergens=[])
    headers_b, _ub, _tb = api.eval_user(city="Bengaluru", diet="veg", allergens=[])
    placed = _place_order(api, headers_a, "D0001", 1)[1]
    order_id = placed["order_id"]

    # Tracking is private to the owner.
    assert api.error_code(api.tool(headers_b, "track_order", {"order_id": order_id})) == "NOT_FOUND"
    assert api.error_code(api.tool(headers_b, "cancel_order", {"order_id": order_id})) == "NOT_FOUND"

    tracked = api.tool_ok(headers_a, "track_order", {"order_id": order_id})
    assert tracked["status"] == "PLACED"
    assert tracked["cancellable"] is True
    assert tracked["timeline"][0]["status"] == "PLACED"
    assert tracked["total"] == DISHES["D0001"]["price"]

    # Simulate elapsed time: the lazy simulator advances to DELIVERED and persists events.
    with SessionLocal() as db:
        order = db.get(Order, order_id)
        assert order is not None
        order.placed_at = utcnow() - timedelta(minutes=10)
        for event in order.events:
            event.created_at = order.placed_at
        db.commit()
    delivered = api.tool_ok(headers_a, "track_order", {"order_id": order_id})
    assert delivered["status"] == "DELIVERED"
    assert delivered["cancellable"] is False
    assert delivered["delivered_at"] is not None
    assert [event["status"] for event in delivered["timeline"]] == [
        "PLACED",
        "ACCEPTED",
        "PREPARING",
        "OUT_FOR_DELIVERY",
        "DELIVERED",
    ]
    too_late = api.tool(headers_a, "cancel_order", {"order_id": order_id})
    assert too_late.status_code == 409
    assert api.error_code(too_late) == "NOT_CANCELLABLE"

    # A fresh order can be cancelled; CANCELLED is terminal.
    placed2 = _place_order(api, headers_a, "D0001", 1)[1]
    cancelled = api.tool_ok(headers_a, "cancel_order", {"order_id": placed2["order_id"], "reason": "changed mind"})
    assert cancelled["status"] == "CANCELLED"
    assert cancelled["cancellable"] is False
    again = api.tool(headers_a, "cancel_order", {"order_id": placed2["order_id"]})
    assert again.status_code == 409
    assert api.error_code(again) == "NOT_CANCELLABLE"

    # A cancelled order never advances even after simulated time passes.
    with SessionLocal() as db:
        order = db.get(Order, placed2["order_id"])
        assert order is not None
        order.placed_at = utcnow() - timedelta(minutes=10)
        db.commit()
    still_cancelled = api.tool_ok(headers_a, "track_order", {"order_id": placed2["order_id"]})
    assert still_cancelled["status"] == "CANCELLED"

    # Order list and REST aliases reflect both orders, newest first.
    listed = client.get("/api/orders", headers=headers_a).json()
    assert listed["count"] == 2
    ids = [o["order_id"] for o in listed["orders"]]
    assert set(ids) == {order_id, placed2["order_id"]}
    fetched = client.get(f"/api/orders/{order_id}", headers=headers_a)
    assert fetched.status_code == 200
    assert fetched.json()["status"] == "DELIVERED"
    rest_cancel = client.post(f"/api/orders/{placed2['order_id']}/cancel", json={}, headers=headers_a)
    assert rest_cancel.status_code == 409
    assert rest_cancel.json()["error"]["code"] == "NOT_CANCELLABLE"
