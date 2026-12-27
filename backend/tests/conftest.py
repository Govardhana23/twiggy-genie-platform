"""Pytest fixtures for the Twiggy Genie backend test suite.

Environment variables are set before any backend module is imported so the
application uses an isolated SQLite database under data/test_twiggy.db.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

TEST_DB = ROOT / "data" / "test_twiggy.db"
for suffix in ("", "-wal", "-shm"):
    candidate = Path(str(TEST_DB) + suffix)
    if candidate.exists():
        candidate.unlink()

os.environ["DATABASE_URL"] = "sqlite:///./data/test_twiggy.db"
os.environ["ENVIRONMENT"] = "test"
os.environ["AUTO_SEED"] = "true"
os.environ["JWT_SECRET"] = "pytest-only-secret-for-twiggy-genie-tests-0123456789"
os.environ["LLM_API_KEY"] = ""
os.environ["MCP_ALLOWED_HOSTS"] = ""
os.environ["MCP_ALLOWED_ORIGINS"] = ""
os.environ["RENDER_EXTERNAL_HOSTNAME"] = ""
os.environ["PYTHONIOENCODING"] = "utf-8"

from fastapi.testclient import TestClient  # noqa: E402

from backend.app.main import app  # noqa: E402


@pytest.fixture(scope="session")
def client():
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


class ApiClient:
    """Small convenience wrapper around the public HTTP API."""

    def __init__(self, client: TestClient) -> None:
        self.client = client

    def eval_user(self, **profile: Any) -> tuple[dict[str, str], dict[str, Any], str]:
        payload = {k: v for k, v in profile.items() if v is not None}
        response = self.client.post("/api/eval/token", json=payload)
        assert response.status_code == 200, response.text
        data = response.json()
        token = data["token"]
        return {"Authorization": f"Bearer {token}"}, data["user"], token

    def tool(self, headers: dict[str, str], name: str, arguments: dict[str, Any] | None = None):
        return self.client.post(f"/api/{name}", json=arguments or {}, headers=headers)

    def tool_ok(self, headers: dict[str, str], name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        response = self.tool(headers, name, arguments)
        assert response.status_code == 200, f"{name} failed: {response.status_code} {response.text}"
        return response.json()

    def error_code(self, response) -> str:
        payload = response.json()
        assert "error" in payload, payload
        return payload["error"]["code"]

    def chat(self, headers: dict[str, str], message: str, session_id: str | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {"message": message}
        if session_id:
            payload["session_id"] = session_id
        response = self.client.post("/api/chat", json=payload, headers=headers, timeout=60)
        assert response.status_code == 200, response.text
        return response.json()


@pytest.fixture()
def api(client: TestClient) -> ApiClient:
    return ApiClient(client)
