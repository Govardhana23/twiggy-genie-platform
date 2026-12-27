"""ASGI bearer-authentication guard for the /mcp endpoint."""

from __future__ import annotations

from typing import Any, Awaitable, Callable

from starlette.datastructures import Headers
from starlette.responses import JSONResponse

from backend.app.db import SessionLocal
from backend.app.errors import AppError
from backend.app.security.auth import authenticate_bearer_header

Scope = dict[str, Any]
Receive = Callable[[], Awaitable[dict[str, Any]]]
Send = Callable[[dict[str, Any]], Awaitable[None]]


class AuthenticatedMCPApp:
    """Require a valid bearer token for every MCP HTTP request.

    On success the authenticated user id is written into the ASGI scope state,
    where MCP tools read it from the current Starlette Request. No token or
    user id is accepted from tool arguments.
    """

    def __init__(self, inner: Any) -> None:
        self.inner = inner

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":  # pragma: no cover - HTTP only route
            await self.inner(scope, receive, send)
            return
        headers = Headers(scope=scope)
        authorization = headers.get("authorization")
        try:
            if not authorization:
                raise AppError(
                    "UNAUTHORIZED",
                    "Missing Authorization header. Send 'Authorization: Bearer <token>'.",
                    status_code=401,
                )
            db = SessionLocal()
            try:
                auth = authenticate_bearer_header(db, authorization)
                user_id = auth.user.id
            finally:
                db.close()
        except AppError as exc:
            response = JSONResponse(
                exc.to_payload(),
                status_code=401,
                headers={"WWW-Authenticate": 'Bearer realm="twiggy-genie-mcp"'},
            )
            await response(scope, receive, send)
            return
        state = scope.setdefault("state", {})
        state["user_id"] = user_id
        await self.inner(scope, receive, send)
