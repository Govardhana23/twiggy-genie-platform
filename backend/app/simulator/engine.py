"""Deterministic elapsed-time order lifecycle simulator.

No paid worker or external queue is required. A placed order moves through
PLACED -> ACCEPTED -> PREPARING -> OUT_FOR_DELIVERY -> DELIVERED at a fixed
per-stage interval captured when the order is placed. Progress is persisted on
every read, so restarts catch up from timestamps without losing events.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.constants import ORDER_STATUSES
from backend.app.models import Order, OrderEvent
from backend.app.utils import utcnow

STAGE_MESSAGES: dict[str, str] = {
    "PLACED": "Order received by Twiggy Genie.",
    "ACCEPTED": "The restaurant accepted your order.",
    "PREPARING": "The kitchen is preparing your food.",
    "OUT_FOR_DELIVERY": "Your order is out for delivery.",
    "DELIVERED": "Order delivered. Enjoy your meal!",
}


def advance_order(db: Session, order: Order, now: datetime | None = None) -> bool:
    """Persist any lifecycle stages reached by the elapsed time.

    Returns True when the status changed. Cancelled and delivered orders are
    terminal. Callers should commit the session.
    """
    if order.status in {"CANCELLED", "DELIVERED"}:
        return False
    now = now or utcnow()
    step = float(order.stage_seconds or 0.001)
    if step <= 0:
        step = 0.001
    elapsed = max(0.0, (now - order.placed_at).total_seconds())
    target_index = min(len(ORDER_STATUSES) - 1, int(elapsed // step))
    try:
        current_index = ORDER_STATUSES.index(order.status)
    except ValueError:
        current_index = 0
    if target_index <= current_index:
        return False

    for index in range(current_index + 1, target_index + 1):
        status = ORDER_STATUSES[index]
        event_time = min(now, order.placed_at + timedelta(seconds=step * index))
        order.status = status
        event = OrderEvent(
            order_id=order.id,
            status=status,
            message=STAGE_MESSAGES[status],
            created_at=event_time,
        )
        db.add(event)
        # The events collection is eager-loaded when the order is read; keep it
        # in sync so the returned tracking payload includes the new stages.
        if event not in order.events:
            order.events.append(event)
        if status == "DELIVERED":
            order.delivered_at = event_time
    order.updated_at = now
    db.flush()
    return True


def advance_all_active_orders(db: Session, now: datetime | None = None) -> int:
    now = now or utcnow()
    orders = db.scalars(
        select(Order).where(Order.status.notin_(["CANCELLED", "DELIVERED"]))
    ).all()
    changed = 0
    for order in orders:
        if advance_order(db, order, now):
            changed += 1
    return changed
