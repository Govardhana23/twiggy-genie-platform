# syntax=docker/dockerfile:1

# ---------------------------------------------------------------------------
# Stage 1 — build the static Next.js frontend (exported to /build/frontend_dist)
# ---------------------------------------------------------------------------
FROM node:24-alpine AS frontend-build
WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build \
    && mkdir -p /build/frontend_dist \
    && cp -r /build/out/. /build/frontend_dist/

# ---------------------------------------------------------------------------
# Stage 2 — Python 3.11 runtime serving the API, MCP endpoint and frontend
# ---------------------------------------------------------------------------
FROM python:3.11-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Application code, dataset (raw + processed artifacts) and evaluation harness.
COPY backend ./backend
COPY agent ./agent
COPY mcp_server ./mcp_server
COPY evaluations ./evaluations
COPY scripts ./scripts
COPY dataset ./dataset
COPY pytest.ini ./

# Static export built in stage 1 — served by FastAPI from settings.frontend_dist.
COPY --from=frontend-build /build/frontend_dist ./frontend_dist

# Writable data directory (SQLite database lives here by default) + non-root user.
RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin twiggy \
    && mkdir -p /app/data \
    && chown -R twiggy:twiggy /app

USER twiggy

ENV DATABASE_URL="sqlite:///./data/twiggy.db" \
    ENVIRONMENT="production" \
    PORT="8000"

EXPOSE 8000
VOLUME ["/app/data"]

HEALTHCHECK --interval=30s --timeout=5s --start-period=25s --retries=3 \
    CMD curl -fsS "http://127.0.0.1:${PORT}/readyz" || exit 1

CMD ["sh", "-c", "exec uvicorn backend.app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
