"""Single tool layer shared by REST wrappers, MCP tools and the Genie agent."""

from __future__ import annotations

import time
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy.orm import Session

from backend.app.errors import AppError
from backend.app.models import ToolCall, User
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
from backend.app.services import commerce
from backend.app.utils import json_dumps

TOOL_INPUT_MODELS: dict[str, type[BaseModel]] = {
    "search_restaurants": SearchRestaurantsInput,
    "get_menu": GetMenuInput,
    "add_to_cart": AddToCartInput,
    "view_cart": ViewCartInput,
    "preview_order": PreviewOrderInput,
    "place_order": PlaceOrderInput,
    "track_order": TrackOrderInput,
    "cancel_order": CancelOrderInput,
}

TOOL_HANDLERS = {
    "search_restaurants": commerce.search_restaurants,
    "get_menu": commerce.get_menu,
    "add_to_cart": commerce.add_to_cart,
    "view_cart": commerce.view_cart,
    "preview_order": commerce.preview_order,
    "place_order": commerce.place_order,
    "track_order": commerce.track_order,
    "cancel_order": commerce.cancel_order,
}

TOOL_NAMES: tuple[str, ...] = tuple(TOOL_INPUT_MODELS.keys())


def _validation_details(exc: ValidationError) -> list[dict[str, Any]]:
    details: list[dict[str, Any]] = []
    for err in exc.errors(include_url=False, include_context=False, include_input=False):
        details.append({"loc": list(err.get("loc", [])), "msg": err.get("msg", "Invalid value"), "type": err.get("type")})
    return details


def _summarize_result(tool_name: str, result: dict[str, Any]) -> str:
    try:
        if tool_name == "search_restaurants":
            ids = [r.get("id") for r in result.get("restaurants", [])][:8]
            return f"count={result.get('count', 0)} restaurants={ids}"
        if tool_name == "get_menu":
            rest = result.get("restaurant", {})
            return (
                f"restaurant={rest.get('id')} dishes={result.get('count')} "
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
                f"requires_high_value_confirmation={result.get('requires_high_value_confirmation')}"
            )
        if tool_name == "place_order":
            return f"order_id={result.get('order_id')} total={result.get('total')} status={result.get('status')}"
        if tool_name in {"track_order", "cancel_order"}:
            return f"order_id={result.get('order_id')} status={result.get('status')} total={result.get('total')}"
        return f"keys={sorted(result.keys())[:10]}"
    except Exception:
        return "completed"


def _log_call(
    db: Session,
    *,
    user_id: str | None,
    tool_name: str,
    arguments: dict[str, Any],
    ok: bool,
    error_code: str | None,
    duration_ms: int,
    result_summary: str | None,
    channel: str,
) -> None:
    try:
        args_json = json_dumps(arguments)[:8000]
    except Exception:
        args_json = "{}"
    call = ToolCall(
        user_id=user_id,
        tool_name=tool_name,
        arguments_json=args_json,
        ok=ok,
        error_code=error_code,
        duration_ms=duration_ms,
        result_summary=(result_summary or "")[:4000],
        channel=channel,
    )
    db.add(call)


def invoke_tool(
    db: Session,
    user_id: str,
    tool_name: str,
    arguments: dict[str, Any] | BaseModel | None = None,
    *,
    channel: str = "api",
) -> dict[str, Any]:
    """Validate arguments, execute one of the eight tools, log telemetry, commit.

    Raises AppError with a stable code/message/details. On any error all
    partial database changes from the tool are rolled back.
    """
    started = time.perf_counter()
    if tool_name not in TOOL_HANDLERS:
        raise AppError("INVALID_REQUEST", f"Unknown tool: {tool_name}", details={"available_tools": list(TOOL_NAMES)})
    model_cls = TOOL_INPUT_MODELS[tool_name]
    handler = TOOL_HANDLERS[tool_name]

    if isinstance(arguments, BaseModel):
        raw_args = arguments.model_dump()
    elif arguments is None:
        raw_args = {}
    elif isinstance(arguments, dict):
        raw_args = arguments
    else:
        raise AppError("INVALID_REQUEST", "Tool arguments must be a JSON object")

    user_id_for_log: str | None = user_id
    try:
        user = db.get(User, user_id)
        if user is None:
            raise AppError("UNAUTHORIZED", "User no longer exists")
        try:
            payload = arguments if isinstance(arguments, model_cls) else model_cls.model_validate(raw_args)
        except ValidationError as exc:
            raise AppError("INVALID_REQUEST", "Tool arguments are invalid", details={"errors": _validation_details(exc)}) from exc
        result = handler(db, user, payload)
        if not isinstance(result, dict):
            raise AppError("INTERNAL_ERROR", "Tool returned an invalid response")
        db.flush()
        duration_ms = int((time.perf_counter() - started) * 1000)
        _log_call(
            db,
            user_id=user.id,
            tool_name=tool_name,
            arguments=raw_args,
            ok=True,
            error_code=None,
            duration_ms=duration_ms,
            result_summary=_summarize_result(tool_name, result),
            channel=channel,
        )
        db.commit()
        return result
    except AppError as exc:
        db.rollback()
        duration_ms = int((time.perf_counter() - started) * 1000)
        try:
            if user_id_for_log and db.get(User, user_id_for_log) is None:
                user_id_for_log = None
            _log_call(
                db,
                user_id=user_id_for_log,
                tool_name=tool_name,
                arguments=raw_args,
                ok=False,
                error_code=exc.code,
                duration_ms=duration_ms,
                result_summary=exc.message,
                channel=channel,
            )
            db.commit()
        except Exception:
            db.rollback()
        raise
    except Exception as exc:  # pragma: no cover - defensive boundary
        db.rollback()
        duration_ms = int((time.perf_counter() - started) * 1000)
        try:
            if user_id_for_log and db.get(User, user_id_for_log) is None:
                user_id_for_log = None
            _log_call(
                db,
                user_id=user_id_for_log,
                tool_name=tool_name,
                arguments=raw_args,
                ok=False,
                error_code="INTERNAL_ERROR",
                duration_ms=duration_ms,
                result_summary=f"Unexpected error: {type(exc).__name__}",
                channel=channel,
            )
            db.commit()
        except Exception:
            db.rollback()
        raise AppError("INTERNAL_ERROR", "The tool could not complete the request.") from exc
