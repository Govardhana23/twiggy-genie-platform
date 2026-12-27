"""FastAPI application entrypoint for Twiggy Genie.

Serves the REST API, the agent chat endpoints, the authenticated Streamable
HTTP MCP endpoint at /mcp and the exported Next.js frontend when present.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.routing import Route

from backend.app.api.routes import router as api_router
from backend.app.config import settings
from backend.app.db import SessionLocal, init_db
from backend.app.errors import ERROR_STATUS, AppError, error_payload
from backend.app.services.importer import ensure_seeded
from mcp_server.auth.middleware import AuthenticatedMCPApp
from mcp_server.server import get_session_manager

logger = logging.getLogger("twiggy_genie")
logging.basicConfig(level=getattr(logging, settings.log_level.upper(), logging.INFO))

MAX_REQUEST_BYTES = 1_000_000


class _DynamicMCPHandler:
    """Forwards to the MCP HTTP handler created for the current app lifespan."""

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        from mcp_server import server as mcp_runtime

        await mcp_runtime.get_http_handler()(scope, receive, send)


MCP_ROUTE = Route(
    "/mcp",
    endpoint=AuthenticatedMCPApp(_DynamicMCPHandler()),
    methods=None,
    name="mcp-streamable-http",
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    if settings.auto_seed:
        with SessionLocal() as db:
            report = ensure_seeded(db)
            counts = report.get("counts", {})
            print(
                f"[twiggy-genie] dataset {report.get('status')} "
                f"restaurants={counts.get('restaurants')} dishes={counts.get('dishes')} "
                f"intents={counts.get('intents')}"
            )
    import mcp_server.server as mcp_runtime

    manager = mcp_runtime.reset_mcp_runtime()
    async with manager.run():
        logger.info("Twiggy Genie started (env=%s)", settings.environment)
        yield
    logger.info("Twiggy Genie stopped")


def _fastapi_http_exception_payload(status_code: int) -> tuple[str, str]:
    if status_code == 404:
        return "NOT_FOUND", "Route not found."
    if status_code == 405:
        return "METHOD_NOT_ALLOWED", "Method not allowed for this route."
    for code, status in ERROR_STATUS.items():
        if status == status_code:
            return code, "Request failed."
    return ("HTTP_ERROR", "Request failed.")


def _frontend_file(base: Path, full_path: str) -> Path | None:
    """Resolve a path inside the exported frontend (never escapes base)."""
    rel = full_path.strip("/")
    if rel.startswith(("api/", "mcp")) or rel in {"api", "mcp"}:
        return None
    base_resolved = base.resolve()
    candidates: list[Path] = []
    if rel:
        try:
            direct = (base_resolved / rel).resolve()
        except (OSError, ValueError):
            return None
        if not str(direct).startswith(str(base_resolved)):
            return None
        candidates.append(direct)
        if not rel.endswith("/"):
            candidates.append(direct / "index.html")
            candidates.append(direct.with_suffix(".html"))
    for candidate in candidates:
        try:
            if candidate.is_file() and str(candidate.resolve()).startswith(str(base_resolved)):
                return candidate
        except OSError:
            continue
    index = base_resolved / "index.html"
    return index if index.is_file() else None


def create_app() -> FastAPI:
    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description=(
            "Twiggy Genie food ordering API. All dietary, allergen, city, price and "
            "confirmation rules are enforced server-side. MCP clients connect to /mcp "
            "with a bearer token; REST equivalents of the eight tools live under /api/<tool_name>."
        ),
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_origin_regex=r"https?://(localhost|127\.0\.0\.1)(:\d+)?$",
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["*"],
    )

    @app.middleware("http")
    async def guard_and_security_headers(request: Request, call_next):
        content_length = request.headers.get("content-length")
        if content_length:
            try:
                if int(content_length) > MAX_REQUEST_BYTES:
                    return JSONResponse(
                        error_payload("PAYLOAD_TOO_LARGE", "Request body is too large."),
                        status_code=413,
                    )
            except ValueError:
                return JSONResponse(error_payload("INVALID_REQUEST", "Invalid Content-Length header."), status_code=400)
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        return response

    # ---- exception envelope handlers --------------------------------------
    @app.exception_handler(AppError)
    async def _app_error_handler(request: Request, exc: AppError) -> JSONResponse:
        headers: dict[str, str] = {}
        if exc.code == "UNAUTHORIZED":
            headers["WWW-Authenticate"] = 'Bearer realm="twiggy-genie"'
        return JSONResponse(exc.to_payload(), status_code=exc.status_code, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def _validation_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors: list[dict[str, Any]] = []
        for err in exc.errors():
            loc = [str(part) for part in err.get("loc", [])]
            msg = str(err.get("msg", "Invalid value"))
            errors.append({"loc": loc, "msg": msg, "type": str(err.get("type", "value_error"))})
        is_json_error = any(e["type"] == "json_invalid" for e in errors)
        code = "INVALID_REQUEST"
        message = "Request body is not valid JSON." if is_json_error else "Request validation failed."
        return JSONResponse(error_payload(code, message, {"errors": errors}), status_code=400)

    @app.exception_handler(StarletteHTTPException)
    async def _http_exception_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code, message = _fastapi_http_exception_payload(exc.status_code)
        headers = getattr(exc, "headers", None) or {}
        return JSONResponse(error_payload(code, message), status_code=exc.status_code, headers=dict(headers))

    @app.exception_handler(Exception)
    async def _unhandled_handler(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled error on %s %s", request.method, request.url.path)
        return JSONResponse(error_payload("INTERNAL_ERROR", "Unexpected server error."), status_code=500)

    app.include_router(api_router)

    # Mount the raw ASGI MCP endpoint after API routes but before the SPA
    # catch-all so /mcp is never swallowed by the frontend fallback.
    app.router.routes.append(MCP_ROUTE)

    # GET serves the SPA/static export; HEAD lets Next.js App Router prefetch
    # probe exported routes without tripping a 405.
    @app.api_route("/{full_path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    async def frontend_or_not_found(full_path: str) -> Any:
        rel = full_path.strip("/")
        base = settings.frontend_dist
        target = _frontend_file(base, full_path) if base.exists() else None
        if target is not None:
            headers: dict[str, str] = {}
            if "/_next/static/" in target.as_posix() or target.suffix in {".js", ".css", ".woff2", ".svg", ".png", ".jpg", ".webp"}:
                headers["Cache-Control"] = "public, max-age=31536000, immutable"
            else:
                headers["Cache-Control"] = "no-cache"
            return FileResponse(target, headers=headers)
        if not rel:
            return JSONResponse(
                {
                    "name": settings.app_name,
                    "version": settings.app_version,
                    "status": "ok",
                    "message": "Frontend is not built yet. API docs at /docs; MCP endpoint at /mcp.",
                    "docs": "/docs",
                    "api": "/api/meta",
                    "mcp": "/mcp",
                }
            )
        raise AppError("NOT_FOUND", "Route not found.", details={"path": "/" + rel})

    return app


app = create_app()
