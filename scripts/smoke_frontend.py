"""Live smoke test for the exported frontend + core API flows.

Usage: python scripts/smoke_frontend.py [--base-url http://127.0.0.1:8000]
Requires a running Twiggy Genie server. Creates one throwaway user.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import uuid

import httpx


def check(condition: object, label: str, detail: str = "") -> bool:
    passed = bool(condition)
    mark = "PASS" if passed else "FAIL"
    print(f"[{mark}] {label}" + (f" — {detail}" if detail else ""))
    return passed


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    base = args.base_url.rstrip("/")
    ok = True
    client = httpx.Client(base_url=base, timeout=30.0)

    # ---- Static pages + structure -----------------------------------------
    landing = client.get("/")
    ok &= check(landing.status_code == 200, "GET / returns 200", str(landing.status_code))
    html = landing.text
    ok &= check("Twiggy Genie" in html, "Landing HTML contains brand")
    ok &= check(not re.search(r"https?://fonts\.(googleapis|gstatic)\.com", html), "No external font requests in HTML")
    assets = sorted(set(re.findall(r'(?:src|href)="(/_next/static/[^"]+)"', html)))
    ok &= check(len(assets) >= 2, "Landing references hashed Next.js assets", f"{len(assets)} assets")
    for asset in assets[:8]:
        r = client.get(asset)
        ok &= check(r.status_code == 200, f"Asset {asset[:60]}… -> 200", r.headers.get("content-type", ""))

    for route in ["/login/", "/signup/", "/chat/", "/orders/", "/profile/", "/connect/"]:
        r = client.get(route)
        ok &= check(r.status_code == 200 and "text/html" in r.headers.get("content-type", ""), f"GET {route} -> 200 HTML", str(r.status_code))

    # Unknown non-API path -> JSON 404 envelope (not HTML)
    r = client.get("/api/definitely-not-a-route")
    ok &= check(r.status_code == 404 and r.json().get("error", {}).get("code") == "NOT_FOUND", "Unknown /api path -> JSON 404 envelope", r.text[:80])

    # /mcp unauthenticated -> 401 JSON
    r = client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
    ok &= check(r.status_code == 401, "/mcp without bearer token -> 401", str(r.status_code))

    meta = client.get("/api/meta").json()
    ok &= check(set(meta["mcp"]["tool_names"]) == {
        "search_restaurants", "get_menu", "add_to_cart", "view_cart",
        "preview_order", "place_order", "track_order", "cancel_order",
    }, "/api/meta exposes the eight required tools")
    ok &= check(client.get("/docs").status_code == 200, "GET /docs (Swagger UI) -> 200")

    # ---- Account flow ------------------------------------------------------
    email = f"smoke-{uuid.uuid4().hex[:10]}@example.com"
    signup = client.post("/api/auth/signup", json={
        "email": email, "password": "smoke-test-pass-1", "name": "Smoke Tester",
        "city": "Bengaluru", "diet": "veg", "allergens": ["peanut"], "budget": 1500,
    })
    ok &= check(signup.status_code == 201, "POST /api/auth/signup -> 201", str(signup.status_code))
    if signup.status_code != 201:
        print(signup.text[:500])
        return 1
    token = signup.json()["token"]
    headers = {"Authorization": f"Bearer {token}"}

    me = client.get("/api/auth/me", headers=headers)
    ok &= check(me.status_code == 200 and me.json()["diet"] == "veg", "GET /api/auth/me reflects profile")
    ok &= check(me.json()["address"] == "City centre, Bengaluru", "Default address set", me.json()["address"])

    # Profile patch
    patch = client.patch("/api/profile", headers=headers, json={"budget": 800, "diet": "jain"})
    ok &= check(patch.status_code == 200 and patch.json()["diet"] == "jain" and patch.json()["budget"] == 800, "PATCH /api/profile updates diet + budget")

    # API tokens for MCP
    created = client.post("/api/tokens", headers=headers, json={"name": "Smoke MCP"})
    ok &= check(created.status_code == 201 and created.json()["token"], "POST /api/tokens creates MCP bearer token")
    tok = created.json()
    listed = client.get("/api/tokens", headers=headers).json()
    ok &= check(any(t["id"] == tok["token_id"] and not t["revoked"] for t in listed["tokens"]), "GET /api/tokens lists new token")

    # Use the API token on MCP tools/list
    mcp_headers = {
        "Authorization": f"Bearer {tok['token']}",
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    r = client.post("/mcp", headers=mcp_headers, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
    tool_names = []
    try:
        body = r.json()
        tool_names = [t["name"] for t in body.get("result", {}).get("tools", [])]
    except Exception:
        pass
    ok &= check(r.status_code == 200 and len(tool_names) == 8, "MCP tools/list with API token returns 8 tools", f"status={r.status_code} tools={len(tool_names)}")

    revoked = client.delete(f"/api/tokens/{tok['token_id']}", headers=headers)
    ok &= check(revoked.status_code == 200 and revoked.json()["revoked"], "DELETE /api/tokens/{id} revokes token")
    r = client.post("/mcp", headers=mcp_headers, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    ok &= check(r.status_code == 401, "Revoked MCP token is rejected (401)", str(r.status_code))

    # ---- Chat SSE order flow ----------------------------------------------
    def chat(message: str, session_id: str | None = None) -> tuple[dict, dict]:
        payload: dict = {"message": message, "stream": True}
        if session_id:
            payload["session_id"] = session_id
        events: dict[str, int] = {"trace": 0, "token": 0, "done": 0}
        done_payload: dict = {}
        with client.stream("POST", "/api/chat", headers=headers, json=payload) as resp:
            if resp.status_code != 200:
                return {"error": {"status": resp.status_code, "body": resp.read().decode()[:300]}}, events
            current_event = None
            data_lines: list[str] = []
            for line in resp.iter_lines():
                if line == "":
                    if data_lines:
                        data = json.loads("\n".join(data_lines))
                        events[current_event or "message"] = events.get(current_event or "message", 0) + 1
                        if current_event == "done":
                            done_payload = data
                    current_event, data_lines = None, []
                elif line.startswith("event:"):
                    current_event = line[6:].strip()
                elif line.startswith("data:"):
                    data_lines.append(line[5:].strip())
        return done_payload, events

    first, ev = chat("order something spicy under 300, no peanuts, I am vegetarian")
    ok &= check(bool(first.get("reply")) and ev.get("done") == 1, "POST /api/chat streams SSE trace/token/done", f"events={ev}")
    ok &= check(ev.get("trace", 0) >= 2 and ev.get("token", 0) >= 1, "SSE stream emitted trace + token events", str(ev))
    sid = first.get("session_id")
    ok &= check(bool(sid), "Chat response includes session_id", str(sid))
    pending = first.get("pending") or {}
    ok &= check(pending.get("type") in {"confirmation", "high_value_confirmation"}, "First turn returns a confirmation pending state", str(pending.get("type")))
    ok &= check(first.get("order") is None, "No order placed before confirmation")
    total = pending.get("total")
    ok &= check(isinstance(total, (int, float)) and total <= 300, "Pending preview total respects budget", str(total))

    second, _ = chat("yes", sid)
    order = second.get("order") or {}
    ok &= check(bool(order.get("order_id")), "Confirming with 'yes' places the order", str(order.get("order_id")))
    ok &= check(order.get("total") == total, "Placed order total matches preview", f"{order.get('total')} vs {total}")
    ok &= check(order.get("delivery_address") == "City centre, Bengaluru", "Order delivered to profile address")

    # Session persistence
    sessions = client.get("/api/chat/sessions", headers=headers).json()
    ok &= check(any(s["id"] == sid for s in sessions["sessions"]), "GET /api/chat/sessions lists new chat")
    sess = client.get(f"/api/chat/sessions/{sid}", headers=headers).json()["session"]
    ok &= check(len(sess["messages"]) == 4, "Session detail contains 4 persisted messages", str(len(sess["messages"])))
    meta_last = sess["messages"][-1]["meta"]
    ok &= check(isinstance(meta_last, dict) and "order" in meta_last, "Persisted assistant meta includes order summary")

    # Orders + tracking + cancel
    orders = client.get("/api/orders", headers=headers).json()
    ok &= check(orders["count"] == 1 and orders["orders"][0]["order_id"] == order["order_id"], "GET /api/orders lists placed order")
    tracked = client.post("/api/track_order", headers=headers, json={"order_id": order["order_id"]})
    ok &= check(tracked.status_code == 200 and tracked.json()["timeline"], "POST /api/track_order returns timeline")
    cancelled = client.post("/api/cancel_order", headers=headers, json={"order_id": order["order_id"], "reason": "smoke test"})
    ok &= check(cancelled.status_code == 200 and cancelled.json()["status"] == "CANCELLED", "POST /api/cancel_order cancels eligible order")

    # Cart snapshot
    cart = client.post("/api/view_cart", headers=headers, json={})
    ok &= check(cart.status_code == 200 and "cart" in cart.json() and "items" in cart.json()["cart"], "POST /api/view_cart returns nested cart snapshot")

    # Tool calls audit trail
    calls = client.get("/api/tool_calls?limit=20", headers=headers).json()
    ok &= check(calls["count"] >= 1 and "tool_name" in calls["tool_calls"][0], "GET /api/tool_calls returns audit trail")

    # Logout revokes session token
    out = client.post("/api/auth/logout", headers=headers, json={})
    ok &= check(out.status_code == 200, "POST /api/auth/logout -> 200")
    after = client.get("/api/auth/me", headers=headers)
    ok &= check(after.status_code == 401, "Session token rejected after logout", str(after.status_code))

    print("\nSMOKE RESULT:", "ALL PASSED" if ok else "FAILURES PRESENT")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
