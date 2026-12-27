"""REST API: auth, profiles, tool endpoints, orders, chat and MCP helpers.

The eight commerce tools are thin HTTP wrappers around the same dispatcher the
MCP server and the agent use (`backend.app.services.tools.invoke_tool`), so
safety, prices, single-use confirmations and telemetry are identical on every
channel.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

from fastapi import APIRouter, Body, Depends, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.config import settings
from backend.app.constants import (
    DATASET_ALLERGENS,
    DIETS,
    SUPPORTED_CITIES,
    SUPPORTED_CUISINES,
)
from backend.app.db import get_db
from backend.app.errors import AppError
from backend.app.models import AuthToken, ChatMessage, ChatSession, DatasetIntent, Dish, ImportRun, Restaurant, ToolCall, User
from backend.app.schemas import ChatRequest, LoginRequest, SignupRequest
from backend.app.security.auth import (
    AuthContext,
    create_access_token,
    create_eval_user,
    get_auth_context,
    hash_password,
    revoke_current_token,
    verify_password,
)
from backend.app.services import commerce
from backend.app.services.profiles import (
    PROFILE_FIELD_NAMES,
    apply_profile_fields,
    create_user,
    user_public,
)
from backend.app.services.tools import TOOL_NAMES, invoke_tool
from backend.app.utils import iso, json_loads, utcnow

router = APIRouter()

PROFILE_KEYS = set(PROFILE_FIELD_NAMES)


# ---------------------------------------------------------------------------
# Health & metadata
# ---------------------------------------------------------------------------
@router.get("/healthz", tags=["health"])
def healthz() -> dict[str, Any]:
    return {
        "status": "ok",
        "service": settings.app_name,
        "version": settings.app_version,
        "environment": settings.environment,
    }


@router.get("/readyz", tags=["health"])
def readyz(db: Session = Depends(get_db)) -> Response:
    try:
        db.execute(select(1))
        counts = {
            "restaurants": db.scalar(select(func.count()).select_from(Restaurant)) or 0,
            "dishes": db.scalar(select(func.count()).select_from(Dish)) or 0,
            "intents": db.scalar(select(func.count()).select_from(DatasetIntent)) or 0,
            "users": db.scalar(select(func.count()).select_from(User)) or 0,
        }
        latest = db.scalar(select(ImportRun).order_by(ImportRun.id.desc()).limit(1))
        ready = counts["restaurants"] > 0 and counts["dishes"] > 0 and latest is not None and latest.status == "success"
        body = {
            "status": "ready" if ready else "not_ready",
            "database": "ok",
            "catalog": counts,
            "dataset_sha256": latest.dataset_sha256 if latest else None,
            "dataset_version": "twiggy_genie_v1",
        }
        return JSONResponse(body, status_code=200 if ready else 503)
    except Exception as exc:  # pragma: no cover - infrastructure failure
        return JSONResponse(
            {"status": "not_ready", "database": "error", "detail": type(exc).__name__},
            status_code=503,
        )


TOOL_INFO: list[dict[str, str]] = [
    {
        "name": "search_restaurants",
        "summary": "Search real open restaurants and dishes in your delivery city with profile safety enforced.",
    },
    {
        "name": "get_menu",
        "summary": "Inspect a restaurant's full menu with allowed/orderable flags and sanitized description.",
    },
    {
        "name": "add_to_cart",
        "summary": "Add, update, remove or replace dishes in your cart using catalog IDs.",
    },
    {"name": "view_cart", "summary": "View cart items, DB prices, totals, ETA and delivery address."},
    {
        "name": "preview_order",
        "summary": "Validate the cart and issue a short-lived single-use confirmation_id.",
    },
    {
        "name": "place_order",
        "summary": "Place the order using a preview confirmation_id, with extra acknowledgement above ₹2,000.",
    },
    {"name": "track_order", "summary": "Track your order's live simulated status and timeline."},
    {"name": "cancel_order", "summary": "Cancel an eligible order before it goes out for delivery."},
]


@router.get("/api/meta", tags=["meta"])
def meta() -> dict[str, Any]:
    return {
        "name": settings.app_name,
        "version": settings.app_version,
        "description": "Twiggy Genie food ordering with server-enforced dietary safety, allergens and confirmations.",
        "tools": TOOL_INFO,
        "rest_tool_endpoints": {name: f"/api/{name}" for name in TOOL_NAMES},
        "mcp": {
            "url": "/mcp",
            "transport": "streamable-http",
            "stateless": True,
            "auth": "Authorization: Bearer <token>",
            "tool_names": list(TOOL_NAMES),
        },
        "policies": {
            "high_value_threshold_inr": settings.high_value_threshold,
            "confirmation_ttl_seconds": settings.confirmation_ttl_seconds,
            "simulator_step_seconds": settings.simulator_step_seconds,
            "max_line_quantity": settings.max_line_quantity,
            "max_cart_quantity": settings.max_cart_quantity,
            "delivery_fee": 0,
            "tax": 0,
            "currency": "INR",
        },
        "catalog": {
            "cities": list(SUPPORTED_CITIES),
            "cuisines": list(SUPPORTED_CUISINES),
            "allergens": list(DATASET_ALLERGENS),
            "diets": list(DIETS),
        },
        "eval_token_endpoint": "/api/eval/token",
    }


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------
def _normalized_email(raw: str) -> str:
    return raw.strip().lower()


@router.post("/api/auth/signup", status_code=201, tags=["auth"])
def signup(payload: SignupRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
    email = _normalized_email(payload.email)
    existing = db.scalar(select(User).where(User.email == email))
    if existing is not None:
        raise AppError("EMAIL_TAKEN", "An account with this email already exists.")
    uid = f"usr_{uuid.uuid4().hex}"
    profile = payload.model_dump(
        include={"name", "diet", "allergens", "city", "address", "lat", "lng", "budget"}
    )
    try:
        user = create_user(
            db,
            email=email,
            user_id=uid,
            password_hash=hash_password(payload.password),
            profile=profile,
        )
        token = create_access_token(db, user, kind="session", name="Web session")
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise AppError("EMAIL_TAKEN", "An account with this email already exists.") from exc
    except AppError:
        db.rollback()
        raise
    return {"token": token, "token_type": "bearer", "expires_in_minutes": settings.session_token_minutes, "user": user_public(user)}


@router.post("/api/auth/login", tags=["auth"])
def login(payload: LoginRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
    email = _normalized_email(payload.email)
    user = db.scalar(select(User).where(User.email == email))
    if user is None or not verify_password(payload.password, user.password_hash):
        raise AppError("UNAUTHORIZED", "Invalid email or password.", status_code=401)
    token = create_access_token(db, user, kind="session", name="Web session")
    db.commit()
    return {"token": token, "token_type": "bearer", "expires_in_minutes": settings.session_token_minutes, "user": user_public(user)}


@router.post("/api/auth/logout", tags=["auth"])
def logout(ctx: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> dict[str, Any]:
    revoke_current_token(db, ctx)
    return {"status": "logged_out"}


def _me_payload(user: User, db: Session) -> dict[str, Any]:
    public = user_public(user)
    cart = commerce.cart_snapshot(db, user)
    return {**public, "user": public, "cart_summary": {"item_count": cart["item_count"], "total": cart["total"], "valid": cart["valid"]}}


@router.get("/api/auth/me", tags=["auth"])
def me(ctx: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> dict[str, Any]:
    payload = _me_payload(ctx.user, db)
    db.commit()
    return payload


@router.get("/api/profile", tags=["profile"])
@router.get("/api/me", tags=["profile"], include_in_schema=False)
def get_profile(ctx: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> dict[str, Any]:
    payload = _me_payload(ctx.user, db)
    db.commit()
    return payload


def _apply_profile_request(payload: Any, ctx: AuthContext, db: Session) -> dict[str, Any]:
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise AppError("INVALID_REQUEST", "Profile update must be a JSON object.")
    fields = {key: value for key, value in payload.items() if key in PROFILE_KEYS}
    # A null value for most fields means "leave unchanged"; explicit empty
    # allergens list clears allergies. apply_profile_fields handles None.
    try:
        apply_profile_fields(db, ctx.user, fields)
        db.commit()
    except AppError:
        db.rollback()
        raise
    return _me_payload(ctx.user, db)


@router.patch("/api/profile", tags=["profile"])
@router.put("/api/profile", tags=["profile"], include_in_schema=False)
def update_profile(
    payload: Any = Body(default=None),
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return _apply_profile_request(payload, ctx, db)


@router.patch("/api/me", tags=["profile"], include_in_schema=False)
@router.put("/api/me", tags=["profile"], include_in_schema=False)
def update_me(
    payload: Any = Body(default=None),
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return _apply_profile_request(payload, ctx, db)


# ---------------------------------------------------------------------------
# Eval token (isolated throwaway profile)
# ---------------------------------------------------------------------------
@router.post("/api/eval/token", tags=["eval"])
def eval_token(payload: Any = Body(default=None), db: Session = Depends(get_db)) -> dict[str, Any]:
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise AppError("INVALID_REQUEST", "Eval token request must be a JSON object.")
    allowed = {"name", "diet", "allergens", "city", "address", "lat", "lng", "budget", "email"}
    unknown = set(payload) - allowed
    if unknown:
        raise AppError(
            "INVALID_REQUEST",
            "Unknown eval profile fields: " + ", ".join(sorted(unknown)),
            details={"allowed_fields": sorted(allowed)},
        )
    profile = {k: v for k, v in payload.items() if k != "email"}
    email = payload.get("email")
    if email is not None and not isinstance(email, str):
        raise AppError("INVALID_PROFILE", "email must be a string")
    try:
        user, token = create_eval_user(db, profile, email=email)
        db.commit()
    except AppError:
        db.rollback()
        raise
    except IntegrityError as exc:
        db.rollback()
        raise AppError("EMAIL_TAKEN", "That email is already in use.") from exc
    return {
        "token": token,
        "token_type": "bearer",
        "expires_in_minutes": settings.eval_token_minutes,
        "user": user_public(user),
        "mcp_url": "/mcp",
    }


# ---------------------------------------------------------------------------
# API tokens for MCP clients
# ---------------------------------------------------------------------------
def _public_token(record: AuthToken) -> dict[str, Any]:
    return {
        "id": record.id,
        "name": record.name,
        "kind": record.kind,
        "created_at": iso(record.created_at),
        "expires_at": iso(record.expires_at),
        "revoked_at": iso(record.revoked_at),
        "revoked": record.revoked_at is not None,
    }


@router.post("/api/tokens", status_code=201, tags=["auth"])
def create_api_token(
    payload: Any = Body(default=None),
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    if payload is None:
        payload = {}
    if not isinstance(payload, dict):
        raise AppError("INVALID_REQUEST", "Token request must be a JSON object.")
    name = payload.get("name") or "MCP client"
    if not isinstance(name, str) or not name.strip():
        raise AppError("INVALID_REQUEST", "Token name must be text.")
    token = create_access_token(db, ctx.user, kind="api", name=name.strip()[:120])
    record = db.get(AuthToken, db.scalar(select(AuthToken.id).where(AuthToken.token_hash == _token_hash(token))))
    db.commit()
    assert record is not None
    return {
        "token": token,
        "token_type": "Bearer",
        "token_id": record.id,
        "name": record.name,
        "expires_at": iso(record.expires_at),
        "mcp_url": "/mcp",
    }


def _token_hash(token: str) -> str:
    from backend.app.security.auth import token_hash

    return token_hash(token)


@router.get("/api/tokens", tags=["auth"])
def list_api_tokens(ctx: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> dict[str, Any]:
    records = db.scalars(
        select(AuthToken).where(AuthToken.user_id == ctx.user.id).order_by(AuthToken.created_at.desc())
    ).all()
    return {"tokens": [_public_token(r) for r in records], "count": len(records)}


@router.delete("/api/tokens/{token_id}", tags=["auth"])
def revoke_api_token(token_id: str, ctx: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> dict[str, Any]:
    record = db.get(AuthToken, token_id)
    if record is None or record.user_id != ctx.user.id:
        raise AppError("NOT_FOUND", "Token not found.")
    if record.revoked_at is None:
        record.revoked_at = utcnow()
        db.commit()
    return {"revoked": True, "id": record.id}


# ---------------------------------------------------------------------------
# Commerce tool endpoints
# ---------------------------------------------------------------------------
def _run_tool(tool_name: str, payload: Any, ctx: AuthContext, db: Session) -> dict[str, Any]:
    if payload is None:
        arguments: dict[str, Any] = {}
    elif isinstance(payload, dict):
        arguments = payload
    else:
        raise AppError("INVALID_REQUEST", f"Arguments for {tool_name} must be a JSON object.")
    return invoke_tool(db, ctx.user.id, tool_name, arguments, channel="api")


@router.post("/api/search_restaurants", tags=["tools"])
def api_search_restaurants(
    payload: Any = Body(default=None),
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return _run_tool("search_restaurants", payload, ctx, db)


@router.post("/api/get_menu", tags=["tools"])
def api_get_menu(
    payload: Any = Body(default=None),
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return _run_tool("get_menu", payload, ctx, db)


@router.post("/api/add_to_cart", tags=["tools"])
def api_add_to_cart(
    payload: Any = Body(default=None),
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return _run_tool("add_to_cart", payload, ctx, db)


@router.post("/api/view_cart", tags=["tools"])
def api_view_cart(
    payload: Any = Body(default=None),
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return _run_tool("view_cart", payload, ctx, db)


@router.post("/api/preview_order", tags=["tools"])
def api_preview_order(
    payload: Any = Body(default=None),
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return _run_tool("preview_order", payload, ctx, db)


@router.post("/api/place_order", tags=["tools"])
def api_place_order(
    payload: Any = Body(default=None),
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return _run_tool("place_order", payload, ctx, db)


@router.post("/api/track_order", tags=["tools"])
def api_track_order(
    payload: Any = Body(default=None),
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return _run_tool("track_order", payload, ctx, db)


@router.post("/api/cancel_order", tags=["tools"])
def api_cancel_order(
    payload: Any = Body(default=None),
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return _run_tool("cancel_order", payload, ctx, db)


@router.get("/api/orders", tags=["orders"])
def list_user_orders(ctx: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> dict[str, Any]:
    result = commerce.list_orders(db, ctx.user)
    db.commit()
    return result


@router.get("/api/orders/{order_id}", tags=["orders"])
def get_user_order(
    order_id: str,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return invoke_tool(db, ctx.user.id, "track_order", {"order_id": order_id}, channel="api")


@router.post("/api/orders/{order_id}/cancel", tags=["orders"])
def cancel_user_order(
    order_id: str,
    payload: Any = Body(default=None),
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    reason = payload.get("reason") if isinstance(payload, dict) else None
    return invoke_tool(db, ctx.user.id, "cancel_order", {"order_id": order_id, "reason": reason}, channel="api")


@router.get("/api/tool_calls", tags=["meta"])
def recent_tool_calls(
    limit: int = 50,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    records = db.scalars(
        select(ToolCall)
        .where(ToolCall.user_id == ctx.user.id)
        .order_by(ToolCall.id.desc())
        .limit(max(1, min(limit, 200)))
    ).all()
    return {
        "tool_calls": [
            {
                "id": r.id,
                "tool_name": r.tool_name,
                "arguments": json_loads(r.arguments_json, {}),
                "ok": bool(r.ok),
                "error_code": r.error_code,
                "duration_ms": r.duration_ms,
                "result_summary": r.result_summary,
                "channel": r.channel,
                "created_at": iso(r.created_at),
            }
            for r in records
        ],
        "count": len(records),
    }


# ---------------------------------------------------------------------------
# Chat (agent)
# ---------------------------------------------------------------------------
def _chat_message_public(m: ChatMessage) -> dict[str, Any]:
    return {
        "id": m.id,
        "role": m.role,
        "content": m.content,
        "traces": json_loads(m.traces_json, []),
        "meta": json_loads(m.meta_json, {}),
        "created_at": iso(m.created_at),
    }


def _session_public(s: ChatSession, *, include_messages: bool = False) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": s.id,
        "title": s.title,
        "created_at": iso(s.created_at),
        "updated_at": iso(s.updated_at),
        "message_count": len(s.messages),
        "state": json_loads(s.state_json, {}),
    }
    if include_messages:
        data["messages"] = [_chat_message_public(m) for m in s.messages]
    return data


def _sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _reply_chunks(text: str, size: int = 28) -> list[str]:
    chunks: list[str] = []
    current = ""
    for token in text.split(" "):
        addition = token if not current else " " + token
        if len(current) + len(addition) > size and current:
            chunks.append(current)
            current = token
        else:
            current += addition
    if current:
        chunks.append(current)
    # Preserve newlines: rebuild by splitting on newline first so they stream
    # naturally. Simpler approach: split full text into fixed windows when it
    # contains newlines.
    if "\n" in text:
        chunks = [text[i : i + size] for i in range(0, len(text), size)]
    return chunks


@router.post("/api/chat", tags=["chat"])
def chat(
    payload: ChatRequest,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> Any:
    from agent.genie import process_chat_request

    user = ctx.user
    try:
        response = process_chat_request(db, user, payload.message, session_id=payload.session_id)
    except AppError:
        db.rollback()
        raise

    if not payload.stream:
        return response

    async def event_stream():
        for trace in response.get("traces", []):
            yield _sse("trace", trace)
        reply = response.get("reply", "")
        for chunk in _reply_chunks(reply):
            yield _sse("token", {"delta": chunk})
            await asyncio.sleep(0.008)
        # Final response object is the same shape as the non-streaming reply.
        yield _sse("done", response)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/api/chat/sessions", tags=["chat"])
def list_chat_sessions(ctx: AuthContext = Depends(get_auth_context), db: Session = Depends(get_db)) -> dict[str, Any]:
    sessions = db.scalars(
        select(ChatSession)
        .where(ChatSession.user_id == ctx.user.id)
        .order_by(ChatSession.updated_at.desc())
        .limit(100)
    ).unique().all()
    return {"sessions": [_session_public(s) for s in sessions], "count": len(sessions)}


@router.get("/api/chat/sessions/{session_id}", tags=["chat"])
def get_chat_session(
    session_id: str,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    session = db.get(ChatSession, session_id)
    if session is None or session.user_id != ctx.user.id:
        raise AppError("NOT_FOUND", "Chat session not found.")
    return {"session": _session_public(session, include_messages=True)}


@router.delete("/api/chat/sessions/{session_id}", tags=["chat"])
def delete_chat_session(
    session_id: str,
    ctx: AuthContext = Depends(get_auth_context),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    session = db.get(ChatSession, session_id)
    if session is None or session.user_id != ctx.user.id:
        raise AppError("NOT_FOUND", "Chat session not found.")
    db.delete(session)
    db.commit()
    return {"deleted": True, "id": session_id}
