"""Concurrency: single-use confirmations and order cancellation races."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from backend.app.db import SessionLocal
from backend.app.errors import AppError
from backend.app.models import Confirmation, Order
from backend.app.services.profiles import create_user
from backend.app.services.tools import invoke_tool


def _new_user(city: str = "Bengaluru", diet: str = "veg", allergens=None) -> str:
    with SessionLocal() as db:
        user = create_user(
            db,
            email=f"race_{__import__('uuid').uuid4().hex[:10]}@example.com",
            user_id=f"usr_{__import__('uuid').uuid4().hex}",
            password_hash=None,
            profile={"city": city, "diet": diet, "allergens": list(allergens or [])},
            is_eval=True,
        )
        db.commit()
        return user.id


def _claim_confirmation(confirmation_id: str) -> tuple[bool, str | None, str | None]:
    with SessionLocal() as db:
        try:
            result = invoke_tool(
                db,
                _USER_ID,
                "place_order",
                {"confirmation_id": confirmation_id, "user_confirmed": True},
                channel="api",
            )
            return True, result["order_id"], None
        except AppError as exc:
            return False, None, exc.code


_USER_ID = ""


def test_confirmation_is_single_use_under_concurrent_place_attempts():
    global _USER_ID
    _USER_ID = _new_user()
    with SessionLocal() as db:
        invoke_tool(db, _USER_ID, "add_to_cart", {"dish_id": "D0001", "quantity": 1})
        preview = invoke_tool(db, _USER_ID, "preview_order", {})
    cid = preview["confirmation_id"]

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _i: _claim_confirmation(cid), range(4)))

    successes = [r for r in results if r[0]]
    failures = [r for r in results if not r[0]]
    assert len(successes) == 1, results
    assert {f[2] for f in failures} == {"CONFIRMATION_ALREADY_USED"}, failures

    with SessionLocal() as db:
        orders = db.query(Order).filter(Order.user_id == _USER_ID).all()
        assert len(orders) == 1
        assert orders[0].id == successes[0][1]
        record = db.get(Confirmation, cid)
        assert record is not None and record.used_at is not None


def test_superseded_preview_cannot_place_after_newer_preview():
    user_id = _new_user()
    with SessionLocal() as db:
        invoke_tool(db, user_id, "add_to_cart", {"dish_id": "D0001", "quantity": 1})
        first = invoke_tool(db, user_id, "preview_order", {})
        second = invoke_tool(db, user_id, "preview_order", {})
    with SessionLocal() as db:
        try:
            invoke_tool(db, user_id, "place_order", {"confirmation_id": first["confirmation_id"], "user_confirmed": True})
            raise AssertionError("superseded confirmation was accepted")
        except AppError as exc:
            assert exc.code == "CONFIRMATION_INVALID"
    with SessionLocal() as db:
        placed = invoke_tool(db, user_id, "place_order", {"confirmation_id": second["confirmation_id"], "user_confirmed": True})
        assert placed["status"] == "PLACED"


def test_cancel_race_has_one_winner_and_cancelled_is_terminal():
    user_id = _new_user()
    with SessionLocal() as db:
        invoke_tool(db, user_id, "add_to_cart", {"dish_id": "D0001", "quantity": 1})
        preview = invoke_tool(db, user_id, "preview_order", {})
        order = invoke_tool(db, user_id, "place_order", {"confirmation_id": preview["confirmation_id"], "user_confirmed": True})

    def _claim_cancel(_i):
        with SessionLocal() as db:
            try:
                result = invoke_tool(db, user_id, "cancel_order", {"order_id": order["order_id"]}, channel="api")
                return True, result["status"], None
            except AppError as exc:
                return False, None, exc.code

    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(_claim_cancel, range(3)))
    wins = [r for r in results if r[0]]
    losses = [r for r in results if not r[0]]
    assert len(wins) == 1, results
    assert wins[0][1] == "CANCELLED"
    assert {loss[2] for loss in losses} == {"NOT_CANCELLABLE"}
    with SessionLocal() as db:
        fresh = db.get(Order, order["order_id"])
        assert fresh is not None and fresh.status == "CANCELLED"
