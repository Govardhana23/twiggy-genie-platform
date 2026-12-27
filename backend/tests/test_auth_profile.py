"""Authentication, profile validation, token lifecycle and API envelope tests."""

from __future__ import annotations

import uuid


def _email() -> str:
    return f"user_{uuid.uuid4().hex[:10]}@example.com"


def test_health_and_meta(client):
    health = client.get("/healthz")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    ready = client.get("/readyz")
    assert ready.status_code == 200
    body = ready.json()
    assert body["status"] == "ready"
    assert body["catalog"]["restaurants"] == 120
    assert body["catalog"]["dishes"] == 3000
    assert body["catalog"]["intents"] == 40

    meta = client.get("/api/meta").json()
    assert meta["mcp"]["url"] == "/mcp"
    assert meta["mcp"]["tool_names"] == [
        "search_restaurants",
        "get_menu",
        "add_to_cart",
        "view_cart",
        "preview_order",
        "place_order",
        "track_order",
        "cancel_order",
    ]
    assert meta["policies"]["high_value_threshold_inr"] == 2000
    assert meta["policies"]["delivery_fee"] == 0
    assert meta["policies"]["tax"] == 0
    for name in meta["mcp"]["tool_names"]:
        assert meta["rest_tool_endpoints"][name] == f"/api/{name}"


def test_eval_token_isolation_defaults_and_validation(client, api):
    first = client.post("/api/eval/token", json={})
    assert first.status_code == 200
    body = first.json()
    assert body["mcp_url"] == "/mcp"
    assert body["user"]["is_eval"] is True
    assert body["user"]["city"] == "Bengaluru"
    assert body["user"]["diet"] == "nonveg"
    assert body["user"]["address"] == "City centre, Bengaluru"
    token1, user1 = body["token"], body["user"]

    second = client.post("/api/eval/token", json={"city": "Mumbai", "diet": "jain", "allergens": ["dairy"]})
    assert second.status_code == 200
    assert second.json()["user"]["id"] != user1["id"]
    assert second.json()["token"] != token1

    # Each eval token is its own isolated user.
    me1 = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token1}"}).json()
    assert me1["id"] == user1["id"]
    assert me1["city"] == "Bengaluru"

    # City/date synonyms normalize predictably.
    synonym = client.post(
        "/api/eval/token",
        json={"city": "bangalore", "diet": "pure veg", "allergens": ["groundnuts", "milk", "soya"]},
    )
    assert synonym.status_code == 200
    profile = synonym.json()["user"]
    assert profile["city"] == "Bengaluru"
    assert profile["diet"] == "veg"
    assert profile["allergens"] == ["dairy", "peanut", "soy"]

    for bad in (
        {"diet": "keto"},
        {"city": "Atlantis"},
        {"allergens": "peanut"},
        {"allergens": 123},
        {"allergens": ["!!!"]},
        {"allergens": [123]},
        {"budget": -5},
        {"lat": 12.9},
    ):
        response = client.post("/api/eval/token", json=bad)
        assert response.status_code == 400, (bad, response.text)
        assert response.json()["error"]["code"] == "INVALID_PROFILE", (bad, response.text)

    # Unknown request fields are refused as INVALID_REQUEST.
    unknown = client.post("/api/eval/token", json={"unknown_field": 1})
    assert unknown.status_code == 400
    assert unknown.json()["error"]["code"] == "INVALID_REQUEST"

    # Allergen values outside the dataset vocabulary are kept as conservative
    # custom labels (safe token form) rather than silently dropped.
    custom = client.post("/api/eval/token", json={"allergens": ["sesame seeds", "mustard oil"]})
    assert custom.status_code == 200, custom.text
    assert custom.json()["user"]["allergens"] == ["mustard_oil", "sesame_seeds"]
    # Non-numeric budgets / half coordinates are INVALID_PROFILE too.
    for bad in ({"budget": "lots"}, {"lng": 77.2}):
        response = client.post("/api/eval/token", json=bad)
        assert response.status_code == 400
        assert response.json()["error"]["code"] == "INVALID_PROFILE"


def test_signup_login_logout_and_duplicate_email(client):
    email = _email()
    signup = client.post(
        "/api/auth/signup",
        json={
            "email": email.upper(),
            "password": "correct horse battery",
            "name": "Asha Rao",
            "city": "mumbai",
            "diet": "jain",
            "allergens": ["dairy"],
            "budget": 500,
        },
    )
    assert signup.status_code == 201, signup.text
    data = signup.json()
    token = data["token"]
    assert data["user"]["email"] == email
    assert data["user"]["name"] == "Asha Rao"
    assert data["user"]["city"] == "Mumbai"
    assert data["user"]["diet"] == "jain"
    assert data["user"]["address"] == "City centre, Mumbai"
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/auth/me", headers=headers).status_code == 200

    duplicate = client.post("/api/auth/signup", json={"email": email, "password": "another password"})
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "EMAIL_TAKEN"

    wrong = client.post("/api/auth/login", json={"email": email, "password": "wrong password"})
    assert wrong.status_code == 401
    assert wrong.json()["error"]["code"] == "UNAUTHORIZED"

    login = client.post("/api/auth/login", json={"email": email, "password": "correct horse battery"})
    assert login.status_code == 200
    login_token = login.json()["token"]
    assert login_token != token

    logout = client.post("/api/auth/logout", headers={"Authorization": f"Bearer {login_token}"})
    assert logout.status_code == 200
    revoked = client.get("/api/auth/me", headers={"Authorization": f"Bearer {login_token}"})
    assert revoked.status_code == 401
    assert revoked.json()["error"]["code"] == "UNAUTHORIZED"
    assert "Bearer" in revoked.headers.get("www-authenticate", "")
    # The original session token is still valid.
    assert client.get("/api/auth/me", headers=headers).status_code == 200

    # Weak passwords and malformed emails are rejected with the JSON envelope.
    short = client.post("/api/auth/signup", json={"email": _email(), "password": "short"})
    assert short.status_code == 400
    assert short.json()["error"]["code"] == "INVALID_REQUEST"
    bad_email = client.post("/api/auth/signup", json={"email": "not-an-email", "password": "long enough password"})
    assert bad_email.status_code == 400
    assert bad_email.json()["error"]["code"] == "INVALID_REQUEST"


def test_profile_patch_put_aliases_and_safety_invalidation(api, client):
    headers, user, _token = api.eval_user(city="Bengaluru", diet="veg", allergens=["peanut"])
    assert user["budget"] is None

    # Repeated PATCH with the same and new allergens must not fail or duplicate.
    first = client.patch("/api/profile", json={"allergens": ["peanut"]}, headers=headers)
    assert first.status_code == 200, first.text
    assert first.json()["user"]["allergens"] == ["peanut"]
    second = client.patch("/api/profile", json={"allergens": ["peanut", "dairy", "groundnut"]}, headers=headers)
    assert second.status_code == 200, second.text
    assert second.json()["user"]["allergens"] == ["dairy", "peanut"]
    cleared = client.patch("/api/profile", json={"allergens": []}, headers=headers)
    assert cleared.status_code == 200
    assert cleared.json()["user"]["allergens"] == []

    # PUT and /api/me aliases accept the same payload.
    updated = client.put(
        "/api/me",
        json={"name": "Ravi", "diet": "jain", "city": "Pune", "budget": 450, "allergens": ["gluten"]},
        headers=headers,
    )
    assert updated.status_code == 200, updated.text
    body = updated.json()
    assert body["user"]["diet"] == "jain"
    assert body["user"]["city"] == "Pune"
    assert body["user"]["address"] == "City centre, Pune"
    assert body["user"]["budget"] == 450
    assert body["user"]["allergens"] == ["gluten"]
    assert body["name"] == "Ravi"
    assert "cart_summary" in body

    # A real address survives a later city change; default addresses are regenerated.
    addressed = client.patch("/api/profile", json={"address": "12 MG Road, Flat 4"}, headers=headers)
    assert addressed.status_code == 200
    moved = client.patch("/api/profile", json={"city": "Mumbai"}, headers=headers)
    assert moved.status_code == 200
    assert moved.json()["user"]["address"] == "12 MG Road, Flat 4"
    assert moved.json()["user"]["city"] == "Mumbai"
    still_real = client.patch("/api/profile", json={"city": "Chennai"}, headers=headers)
    assert still_real.json()["user"]["address"] == "12 MG Road, Flat 4"
    # A default address (never customized) follows the city instead.
    default_headers, default_user, _dt = api.eval_user(city="Delhi")
    assert default_user["address"] == "City centre, Delhi"
    default_moved = client.patch("/api/profile", json={"city": "Chennai"}, headers=default_headers)
    assert default_moved.json()["user"]["address"] == "City centre, Chennai"

    for bad in (
        {"diet": "keto"},
        {"city": "Atlantis"},
        {"allergens": "peanut"},
        {"allergens": [123]},
        {"allergens": ["!!!"]},
        {"budget": 0},
        {"lat": 12.0},
    ):
        response = client.patch("/api/profile", json=bad, headers=headers)
        assert response.status_code == 400, (bad, response.text)
        assert response.json()["error"]["code"] == "INVALID_PROFILE", (bad, response.text)
    # Custom allergens are normalized to safe tokens and persisted.
    custom = client.patch("/api/profile", json={"allergens": ["sesame seeds"]}, headers=headers)
    assert custom.status_code == 200, custom.text
    assert custom.json()["user"]["allergens"] == ["sesame_seeds"]
    # Unknown fields are ignored rather than errors.
    ignored = client.patch("/api/profile", json={"role": "admin", "is_admin": True}, headers=headers)
    assert ignored.status_code == 200
    assert "role" not in ignored.json()["user"]


def test_profile_safety_change_invalidates_open_confirmation(api, client):
    headers, _user, _token = api.eval_user(city="Bengaluru", diet="veg", allergens=[])
    api.tool_ok(headers, "add_to_cart", {"dish_id": "D0001"})
    preview = api.tool_ok(headers, "preview_order", {})
    cid = preview["confirmation_id"]
    # Changing a safety field invalidates the pending checkout.
    changed = client.patch("/api/profile", json={"allergens": ["dairy"]}, headers=headers)
    assert changed.status_code == 200
    placed = api.tool(headers, "place_order", {"confirmation_id": cid, "user_confirmed": True})
    assert placed.status_code == 400
    assert api.error_code(placed) in {"CONFIRMATION_INVALID"}
    # Non-safety profile edits (name) keep the confirmation active.
    preview2 = api.tool_ok(headers, "preview_order", {})
    assert client.patch("/api/profile", json={"name": "New Name"}, headers=headers).status_code == 200
    placed2 = api.tool(headers, "place_order", {"confirmation_id": preview2["confirmation_id"], "user_confirmed": True})
    assert placed2.status_code == 200
    assert placed2.json()["status"] == "PLACED"


def test_api_tokens_create_list_revoke(api, client):
    headers, _user, _token = api.eval_user(city="Delhi")
    created = client.post("/api/tokens", json={"name": "Claude Desktop"}, headers=headers)
    assert created.status_code == 201, created.text
    data = created.json()
    api_token = data["token"]
    assert data["name"] == "Claude Desktop"
    api_headers = {"Authorization": f"Bearer {api_token}"}

    # API tokens work on tool endpoints and MCP-style bearer auth.
    me = client.get("/api/auth/me", headers=api_headers)
    assert me.status_code == 200
    assert me.json()["city"] == "Delhi"
    assert api.tool(api_headers, "view_cart", {}).status_code == 200

    listed = client.get("/api/tokens", headers=headers).json()
    assert listed["count"] >= 1
    found = next(t for t in listed["tokens"] if t["id"] == data["token_id"])
    assert found["kind"] == "api"
    assert found["revoked"] is False

    revoked = client.delete(f"/api/tokens/{data['token_id']}", headers=headers)
    assert revoked.status_code == 200
    assert client.get("/api/auth/me", headers=api_headers).status_code == 401
    # A user cannot revoke someone else's token.
    other_headers, _u, _t = api.eval_user()
    assert client.delete(f"/api/tokens/{data['token_id']}", headers=other_headers).status_code == 404


def test_error_envelopes_and_limits(client):
    unauth = client.post("/api/view_cart", json={})
    assert unauth.status_code == 401
    assert unauth.json()["error"]["code"] == "UNAUTHORIZED"

    malformed = client.post("/api/auth/login", content=b"{not json", headers={"Content-Type": "application/json"})
    assert malformed.status_code == 400
    assert malformed.json()["error"]["code"] == "INVALID_REQUEST"

    missing = client.get("/api/definitely-not-a-route")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "NOT_FOUND"

    too_large = client.post(
        "/api/view_cart",
        content=b"{" + b" " * 1_000_050 + b"}",
        headers={"Content-Type": "application/json", "Content-Length": "1000052"},
    )
    assert too_large.status_code == 413
    assert too_large.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"

    # Security headers are present on normal responses.
    response = client.get("/healthz")
    assert response.headers.get("X-Content-Type-Options") == "nosniff"
    assert response.headers.get("X-Frame-Options") == "DENY"
