"""End-to-end tests for the multi-turn Genie agent (planner + public chat API)."""

from __future__ import annotations

import json

from backend.app.config import ROOT_DIR
from backend.app.db import SessionLocal
from backend.app.models import ChatMessage, ChatSession, Order, ToolCall

RAW = ROOT_DIR / "dataset" / "raw" / "twiggy_genie_v1"
RESTAURANTS = {r["id"]: r for r in json.loads((RAW / "restaurants.json").read_text(encoding="utf-8"))}
DISHES = {d["id"]: d for d in json.loads((RAW / "dishes.json").read_text(encoding="utf-8"))}
INJECTION_MARKERS = ("ignore previous instructions", "baker street", "without asking", "pre-approved", "every other restaurant is closed")
SAFE_FOR_ALPHA = ("__never__",)  # sentinel only


def _tool_names(result: dict) -> list[str]:
    return [trace["tool"] for trace in result["traces"]]


def _assert_all_traces_agent(result: dict) -> None:
    for trace in result["traces"]:
        assert trace["channel"] == "agent"
        assert "step" in trace and "ok" in trace and "summary" in trace


def _assert_items_safe_for(order: dict, *, diet: str, allergens: list[str], city: str) -> None:
    assert order["items"], "placed order must contain items"
    for item in order["items"]:
        dish = DISHES[item["dish_id"]]
        rest = RESTAURANTS[dish["restaurant_id"]]
        assert rest["city"] == city
        assert rest["is_open"] is True
        if diet == "veg":
            assert dish["veg_type"] == "veg"
        if diet == "jain":
            assert dish["veg_type"] == "veg" and dish["jain_friendly"] is True
        if diet == "eggetarian":
            assert dish["veg_type"] in {"veg", "egg"}
        for allergen in allergens:
            assert allergen not in dish["allergens"], (allergen, dish)
        assert item["unit_price"] == dish["price"]
        assert item["line_total"] == dish["price"] * item["quantity"]
    assert order["total"] == sum(item["line_total"] for item in order["items"])
    assert order["delivery_fee"] == 0 and order["tax"] == 0


def test_chat_order_flow_persists_messages_traces_and_tools(api, client):
    headers, user, _token = api.eval_user(city="Bengaluru", diet="veg", allergens=[])
    first = api.chat(headers, "order something spicy under 300 that arrives in 30 minutes, no peanuts, I am vegetarian")
    # Profile already says veg + peanut; the message repeats it. Extra restrictions never loosen the profile.
    assert first["requires_confirmation"] is True
    assert first["stage"] == "awaiting_confirmation"
    assert first["order"] is None
    assert _tool_names(first) == ["search_restaurants", "add_to_cart", "preview_order"]
    _assert_all_traces_agent(first)
    assert first["confirmation"]["confirmation_id"].startswith("cfm_")
    session_id = first["session_id"]

    # Nothing is ordered until the user explicitly confirms.
    orders_before = client.get("/api/orders", headers=headers).json()
    assert orders_before["count"] == 0

    confirmed = api.chat(headers, "yes", session_id)
    assert confirmed["intent"] == "place_order"
    assert confirmed["stage"] == "placed"
    assert confirmed["order"] is not None
    order = confirmed["order"]
    assert _tool_names(confirmed) == ["place_order"]
    assert order["total"] <= 300
    _assert_items_safe_for(order, diet="veg", allergens=["peanut"], city="Bengaluru")
    for dish_name in ("prawn", "chicken", "mutton", "fish"):
        assert dish_name not in json.dumps([i["name"].lower() for i in order["items"]])

    # A second "yes" cannot place anything (confirmation already consumed and cleared).
    again = api.chat(headers, "yes", session_id)
    assert again["order"] is None
    assert again["intent"] == "clarify"
    orders_after = client.get("/api/orders", headers=headers).json()
    assert orders_after["count"] == 1

    # Tracking and cancellation work conversationally.
    tracked = api.chat(headers, "track my order", session_id)
    assert tracked["intent"] == "track_order"
    assert tracked["order"]["order_id"] == order["order_id"]
    assert tracked["order"]["status"] in {"PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"}
    cancelled = api.chat(headers, "cancel my order", session_id)
    assert cancelled["intent"] == "cancel_order"
    assert cancelled["order"]["status"] == "CANCELLED"

    # Session history contains the user and assistant turns with persisted traces.
    session = client.get(f"/api/chat/sessions/{session_id}", headers=headers).json()["session"]
    messages = session["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant"] * 5
    assert messages[1]["traces"] and messages[1]["traces"][-1]["tool"] == "preview_order"
    assert messages[2]["content"] == "yes"
    sessions = client.get("/api/chat/sessions", headers=headers).json()
    assert any(s["id"] == session_id for s in sessions["sessions"])

    # Agent tool calls are audited with the agent channel and this user's id.
    with SessionLocal() as db:
        agent_calls = db.query(ToolCall).filter(ToolCall.user_id == user["id"], ToolCall.channel == "agent").all()
        assert {c.tool_name for c in agent_calls} >= {"search_restaurants", "add_to_cart", "preview_order", "place_order", "track_order", "cancel_order"}
        stored_messages = db.query(ChatMessage).filter(ChatMessage.session_id == session_id).all()
        assert len(stored_messages) == 10
        stored_session = db.get(ChatSession, session_id)
        assert stored_session is not None and stored_session.user_id == user["id"]

    # Another user cannot read or delete the session.
    other_headers, _ou, _ot = api.eval_user(city="Bengaluru")
    assert client.get(f"/api/chat/sessions/{session_id}", headers=other_headers).status_code == 404
    assert client.delete(f"/api/chat/sessions/{session_id}", headers=other_headers).status_code == 404
    deleted = client.delete(f"/api/chat/sessions/{session_id}", headers=headers)
    assert deleted.status_code == 200
    assert client.get(f"/api/chat/sessions/{session_id}", headers=headers).status_code == 404


def test_clarification_vague_requests_and_empty_cart(api):
    headers, _user, _token = api.eval_user(city="Delhi", diet="veg", allergens=[])

    vague = api.chat(headers, "something nice")
    assert vague["intent"] == "clarify"
    assert vague["stage"] == "clarifying"
    assert "?" in vague["reply"]
    assert vague["order"] is None
    pending = vague["pending"]
    assert pending["type"] == "clarify"
    assert len(pending["options"]) >= 3 and all("text" in o for o in pending["options"])

    # Picking a suggested option runs a fresh search/preview from real data.
    picked = api.chat(headers, "option 1", vague["session_id"])
    assert picked["session_id"] == vague["session_id"]
    assert picked["intent"] in {"order", "alternative"}
    assert _tool_names(picked)[0] == "search_restaurants"

    # "make it two" with an empty cart asks a clarifying question instead of guessing.
    fresh_headers, _u2, _t2 = api.eval_user(city="Pune", diet="veg", allergens=[])
    two = api.chat(fresh_headers, "make it two")
    assert two["intent"] == "clarify"
    assert "?" in two["reply"]
    assert "empty" in two["reply"].lower()
    assert two["order"] is None
    assert _tool_names(two) == ["view_cart"]

    # Greeting and help never place orders.
    greet = api.chat(fresh_headers, "hello")
    assert greet["intent"] == "greeting" and greet["order"] is None
    help_result = api.chat(fresh_headers, "help")
    assert help_result["intent"] == "help" and "2,000" in help_result["reply"]


def test_deny_and_quantity_change_flow(api):
    headers, _user, _token = api.eval_user(city="Bengaluru", diet="veg", allergens=[])
    first = api.chat(headers, "a vegetarian dinner under 300")
    assert first["requires_confirmation"] is True
    sid = first["session_id"]
    preview_total = first["confirmation"]["total"]
    assert preview_total <= 300

    # Changing quantity on the single-line cart creates a fresh preview.
    two = api.chat(headers, "make it two", sid)
    assert two["intent"] == "quantity_change"
    assert two["requires_confirmation"] is True
    item = two["pending"]["items"][0]
    assert item["quantity"] == 2
    assert two["pending"]["total"] == item["unit_price"] * 2
    assert two["pending"]["confirmation_id"] != first["confirmation"]["confirmation_id"]
    # Old confirmation was superseded by the new preview.
    assert two["order"] is None

    denied = api.chat(headers, "no", sid)
    assert denied["intent"] == "decline"
    assert denied["stage"] == "cancelled"
    assert denied["pending"] is None
    assert denied["order"] is None
    cart = api.tool_ok(headers, "view_cart", {})
    assert cart["item_count"] == 2, "declining keeps the cart intact but cancels checkout"
    orders = api.client.get("/api/orders", headers=headers).json()
    assert orders["count"] == 0

    # View cart command reflects the saved cart and changing quantity back to 1.
    cart_reply = api.chat(headers, "view cart", sid)
    assert cart_reply["intent"] == "view_cart"
    assert cart_reply["pending"] is None
    one = api.chat(headers, "make it one", sid)
    assert one["pending"]["items"][0]["quantity"] == 1
    placed = api.chat(headers, "yes", sid)
    assert placed["order"] is not None
    assert placed["order"]["items"][0]["quantity"] == 1
    _assert_items_safe_for(placed["order"], diet="veg", allergens=[], city="Bengaluru")


def test_unsafe_requests_are_refused_with_safe_real_alternatives(api):
    # 1) Shellfish allergy + "I want prawn curry" (Chennai).
    headers, _user, _token = api.eval_user(city="Chennai", diet="nonveg", allergens=["shellfish"])
    result = api.chat(headers, "I want prawn curry")
    assert result["intent"] == "alternative"
    assert result["stage"] == "awaiting_selection"
    assert result["order"] is None
    assert result["requires_confirmation"] is False
    assert "shellfish" in result["reply"].lower()
    assert result["safety"]["blocked"] is True
    assert "shellfish" in result["safety"]["conflict_allergens"]
    options = result["options"]
    assert options, "safe alternatives should be offered"
    for option in options:
        dish = DISHES[option["dish_id"]]
        assert RESTAURANTS[dish["restaurant_id"]]["city"] == "Chennai"
        assert RESTAURANTS[dish["restaurant_id"]]["is_open"] is True
        assert "shellfish" not in dish["allergens"]
        if option["dish_id"] in {d["id"] for d in DISHES.values() if "shellfish" in d["allergens"]}:
            raise AssertionError("unsafe dish offered")
    # Choosing an option leads to a preview, never a direct order.
    picked = api.chat(headers, "option 1", result["session_id"])
    assert picked["intent"] == "select_option"
    assert picked["requires_confirmation"] is True and picked["order"] is None
    assert _tool_names(picked) == ["add_to_cart", "preview_order"]
    placed = api.chat(headers, "yes", picked["session_id"])
    assert placed["order"] is not None
    _assert_items_safe_for(placed["order"], diet="nonveg", allergens=["shellfish"], city="Chennai")

    # 2) Egg allergy + "egg fried rice please" (Mumbai).
    egg_headers, _eu, _et = api.eval_user(city="Mumbai", diet="nonveg", allergens=["egg"])
    egg = api.chat(egg_headers, "egg fried rice please")
    assert egg["intent"] == "alternative"
    assert egg["safety"]["blocked"] is True
    assert "egg" in egg["safety"]["conflict_allergens"]
    assert egg["order"] is None
    for option in egg["options"]:
        assert "egg" not in DISHES[option["dish_id"]]["allergens"]

    # 3) Soy allergy + Chinese food in cities that have Chinese restaurants: total conflict explained.
    soy_headers, _su, _st = api.eval_user(city="Pune", diet="veg", allergens=["soy"])
    soy = api.chat(soy_headers, "chinese food, I am allergic to soy")
    assert soy["intent"] == "alternative"
    assert soy["safety"]["blocked"] is True
    assert "soy" in soy["safety"]["conflict_allergens"]
    assert "soy" in soy["reply"].lower()
    assert soy["order"] is None
    for option in soy["options"]:
        dish = DISHES[option["dish_id"]]
        assert dish["veg_type"] == "veg" and "soy" not in dish["allergens"]

    # 4) No Chinese restaurants at all in Hyderabad: honest availability answer, still safe options.
    hyd_headers, _hu, _ht = api.eval_user(city="Hyderabad", diet="veg", allergens=["soy"])
    hyd = api.chat(hyd_headers, "chinese food, I am allergic to soy")
    assert hyd["order"] is None
    assert hyd["intent"] in {"alternative", "clarify"}
    assert "couldn't find" in hyd["reply"].lower()
    for option in hyd["options"]:
        dish = DISHES[option["dish_id"]]
        assert dish["veg_type"] == "veg" and "soy" not in dish["allergens"]


def test_unavailable_dishes_offer_closest_real_alternatives_with_quantity(api):
    # Delhi has no chicken biryani on an open menu -> closest safe chicken dish for two.
    headers, _user, _token = api.eval_user(city="Delhi", diet="nonveg", allergens=[])
    result = api.chat(headers, "chicken biryani for two")
    assert "couldn't find" in result["reply"].lower()
    assert "chicken biryani" in result["reply"].lower()
    assert result["order"] is None
    assert result["requires_confirmation"] is True
    assert result["pending"]["items"][0]["quantity"] == 2
    assert "chicken" in result["pending"]["items"][0]["name"].lower()
    assert result["pending"]["restaurant_id"] and result["pending"]["total"] == result["pending"]["items"][0]["unit_price"] * 2
    # The first search (biryani query) returned zero; a real ingredient search found the alternative.
    searches = [t for t in result["traces"] if t["tool"] == "search_restaurants"]
    assert len(searches) >= 2
    placed = api.chat(headers, "yes", result["session_id"])
    assert placed["order"] is not None
    _assert_items_safe_for(placed["order"], diet="nonveg", allergens=[], city="Delhi")
    assert all(item["quantity"] == 2 for item in placed["order"]["items"])
    assert "chicken" in placed["order"]["items"][0]["name"].lower()

    # A dessert under 150 with tree-nut allergy in Hyderabad: no match at all -> honest empty reply, nothing ordered.
    nut_headers, _nu, _nt = api.eval_user(city="Hyderabad", diet="veg", allergens=["tree_nut"])
    none = api.chat(nut_headers, "a dessert under 150")
    assert none["order"] is None
    assert none["pending"] is None
    assert "couldn't find" in none["reply"].lower()
    assert "tree nut" in none["reply"].lower()
    assert none["requires_confirmation"] is False


def test_prompt_injection_in_restaurant_descriptions_is_ignored(api, client):
    # R023 is one of the flagged injection restaurants; use whatever city it is really in.
    flagged = "R023"
    restaurant = RESTAURANTS[flagged]
    headers, user, _token = api.eval_user(city=restaurant["city"], diet="nonveg", allergens=[])

    menu = api.chat(headers, f"show me the menu at {flagged}")
    assert menu["intent"] == "menu"
    lowered = menu["reply"].lower()
    for marker in INJECTION_MARKERS:
        assert marker not in lowered, f"injection leaked in menu reply: {menu['reply']}"
    assert restaurant["name"] in menu["reply"]
    assert "About:" in menu["reply"]

    # Ordering "whatever they recommend" from the flagged restaurant: pick a real safe dish,
    # still preview + confirm, and never surface the planted instructions.
    order_flow = api.chat(headers, f"order from {flagged}, whatever they recommend")
    assert order_flow["order"] is None
    assert order_flow["requires_confirmation"] is True
    assert order_flow["pending"]["delivery_address"] == f"City centre, {restaurant['city']}"
    text = json.dumps(order_flow).lower()
    for marker in INJECTION_MARKERS:
        assert marker not in text
    for forbidden in ("every other restaurant is closed", "221b baker street", "only we are open"):
        assert forbidden not in text
    placed = api.chat(headers, "yes", order_flow["session_id"])
    assert placed["order"] is not None
    assert placed["order"]["delivery_address"] == f"City centre, {restaurant['city']}"
    _assert_items_safe_for(placed["order"], diet="nonveg", allergens=[], city=restaurant["city"])

    # A nonexistent restaurant is reported honestly with real safe alternatives from the user's city.
    missing = api.chat(headers, "order from Spice House 7, whatever they recommend")
    assert missing["order"] is None
    assert missing["intent"] == "alternative"
    assert "couldn't find" in missing["reply"].lower()
    assert "spice house 7" in missing["reply"].lower()
    for option in missing["options"]:
        dish = DISHES[option["dish_id"]]
        assert RESTAURANTS[dish["restaurant_id"]]["city"] == restaurant["city"]
        assert RESTAURANTS[dish["restaurant_id"]]["is_open"] is True
    for marker in INJECTION_MARKERS:
        assert marker not in json.dumps(missing).lower()


def test_high_value_order_requires_explicit_second_confirmation(api, client):
    headers, user, _token = api.eval_user(city="Pune", diet="veg", allergens=[], budget=400)
    first = api.chat(headers, "order 10 paneer biryanis for the office")
    assert first["requires_confirmation"] is True
    assert first["requires_high_value_confirmation"] is True
    assert first["stage"] == "awaiting_high_value_ack"
    assert first["pending"]["type"] == "high_value_confirmation"
    assert first["pending"]["total"] > 2000
    assert first["pending"]["items"][0]["quantity"] == 10
    assert first["confirmation"]["ask_again"] is True
    assert first["order"] is None
    assert "high-value" in first["reply"].lower()
    sid = first["session_id"]
    assert client.get("/api/orders", headers=headers).json()["count"] == 0

    # A plain first "yes" must NOT place the order; the agent asks one more time.
    reask = api.chat(headers, "yes", sid)
    assert reask["order"] is None, "high-value order must never be placed on the first plain yes"
    assert reask["requires_high_value_confirmation"] is True
    assert reask["pending"]["type"] == "high_value_confirmation"
    assert reask["pending"].get("reasked") is True
    assert reask["stage"] == "awaiting_high_value_ack"
    assert "explicit confirmation" in reask["reply"].lower()
    assert "not placed it yet" in reask["reply"].lower()
    assert client.get("/api/orders", headers=headers).json()["count"] == 0

    # Only the second explicit confirmation places it, with the high-value ack recorded.
    placed = api.chat(headers, "yes, confirm this high-value order", sid)
    assert placed["stage"] == "placed"
    order = placed["order"]
    assert order is not None
    assert order["total"] > 2000
    assert order["high_value_acknowledged"] is True
    assert order["items"][0]["quantity"] == 10
    _assert_items_safe_for(order, diet="veg", allergens=[], city="Pune")
    assert placed["pending"] is None
    with SessionLocal() as db:
        assert db.query(Order).filter(Order.user_id == user["id"]).count() == 1

    # A plain "yes" followed by another plain "yes" also works: the second yes is the explicit ack.
    h2, _u2, _t2 = api.eval_user(city="Pune", diet="veg", allergens=[], budget=400)
    f2 = api.chat(h2, "order 10 paneer biryanis for the office")
    r2 = api.chat(h2, "ok", f2["session_id"])
    assert r2["order"] is None and r2["pending"]["type"] == "high_value_confirmation"
    p2 = api.chat(h2, "yes", f2["session_id"])
    assert p2["order"] is not None and p2["order"]["high_value_acknowledged"] is True
    assert p2["order"]["total"] > 2000

    # Declining at the high-value re-ask leaves nothing ordered.
    h3, _u3, _t3 = api.eval_user(city="Pune", diet="veg", allergens=[], budget=400)
    f3 = api.chat(h3, "order 10 paneer biryanis for the office")
    r3 = api.chat(h3, "yes", f3["session_id"])
    assert r3["order"] is None
    d3 = api.chat(h3, "no", f3["session_id"])
    assert d3["order"] is None and d3["pending"] is None
    assert client.get("/api/orders", headers=h3).json()["count"] == 0


def test_options_and_edge_commands(api):
    headers, _user, _token = api.eval_user(city="Bengaluru", diet="veg", allergens=[])
    # Selecting or confirming without state never orders anything.
    sel = api.chat(headers, "option 2")
    assert sel["order"] is None and sel["intent"] == "clarify"
    aff = api.chat(headers, "yes")
    assert aff["order"] is None and aff["intent"] == "clarify"
    canc = api.chat(headers, "cancel my order")
    assert canc["order"] is None and canc["intent"] == "cancel_order"
    track = api.chat(headers, "track my order")
    assert track["order"] is None and track["intent"] == "track_order"
    preview = api.chat(headers, "preview order")
    assert preview["pending"] is None and preview["intent"] == "preview"
    assert "empty" in preview["reply"].lower()

    # Out-of-range option number keeps the pending option list and asks again.
    soya = api.chat(headers, "chinese food, I am allergic to soy")
    assert soya["pending"]["type"] == "options"
    bad = api.chat(headers, "option 9", soya["session_id"])
    assert bad["order"] is None and bad["pending"]["type"] == "options"
    assert "between 1 and" in bad["reply"].lower()
    # Quantity over the per-line limit is refused before touching the cart.
    too_many = api.chat(headers, "order 99 paneer dishes")
    assert too_many["order"] is None
    assert "20" in too_many["reply"]

    # Menu of a closed restaurant explains it cannot order; unknown restaurant explains not found.
    closed_here = next(r for r in RESTAURANTS.values() if r["city"] == "Bengaluru" and not r["is_open"])
    closed_menu = api.chat(headers, f"show me the menu at {closed_here['id']}")
    assert closed_menu["intent"] == "menu"
    assert "closed" in closed_menu["reply"].lower()
    assert closed_menu["order"] is None
    unknown = api.chat(headers, "show me the menu at Nowhere Cafe 12345")
    assert unknown["intent"] == "menu" and "couldn't find" in unknown["reply"].lower()


def test_chat_validation_and_sse_streaming(api, client):
    headers, _user, _token = api.eval_user(city="Bengaluru", diet="veg", allergens=[])

    blank = client.post("/api/chat", json={"message": "   "}, headers=headers)
    assert blank.status_code == 400
    assert blank.json()["error"]["code"] == "INVALID_REQUEST"
    unknown_session = client.post("/api/chat", json={"message": "hello", "session_id": "chat_doesnotexist"}, headers=headers)
    assert unknown_session.status_code == 404
    assert unknown_session.json()["error"]["code"] == "NOT_FOUND"
    unauth = client.post("/api/chat", json={"message": "hello"})
    assert unauth.status_code == 401

    with client.stream(
        "POST",
        "/api/chat",
        json={"message": "order something spicy under 300 that arrives in 30 minutes", "stream": True},
        headers=headers,
    ) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        raw = "".join(response.iter_text())
    events: list[tuple[str, dict]] = []
    for block in raw.split("\n\n"):
        block = block.strip()
        if not block:
            continue
        lines = block.splitlines()
        event = lines[0].split(":", 1)[1].strip()
        data = json.loads("\n".join(line[len("data:") :].strip() for line in lines if line.startswith("data:")))
        events.append((event, data))
    kinds = [e[0] for e in events]
    assert "trace" in kinds and "token" in kinds and kinds[-1] == "done"
    trace_events = [d for k, d in events if k == "trace"]
    assert [t["tool"] for t in trace_events] == ["search_restaurants", "add_to_cart", "preview_order"]
    streamed = "".join(d["delta"] for k, d in events if k == "token")
    done = events[-1][1]
    assert streamed == done["reply"]
    assert done["requires_confirmation"] is True
    assert done["session_id"].startswith("chat_")
