"""Application configuration loaded from environment variables / .env."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ROOT_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "Twiggy Genie"
    app_version: str = "1.0.0"
    environment: str = "development"
    log_level: str = "INFO"

    # Storage ---------------------------------------------------------------
    database_url: str = "sqlite:///./data/twiggy.db"
    dataset_dir: Path = ROOT_DIR / "dataset" / "raw" / "twiggy_genie_v1"
    dataset_archive: Path = ROOT_DIR / "dataset" / "raw" / "archive" / "1797832421911-twiggy_genie_v1.zip"
    processed_dir: Path = ROOT_DIR / "dataset" / "processed"
    frontend_dist: Path = ROOT_DIR / "frontend_dist"
    auto_seed: bool = True

    # Authentication --------------------------------------------------------
    jwt_secret: str = Field(
        default="dev-only-change-me-before-deploying-twiggy-genie-2026",
        min_length=16,
    )
    jwt_algorithm: str = "HS256"
    jwt_issuer: str = "twiggy-genie"
    session_token_minutes: int = 60 * 24 * 7
    eval_token_minutes: int = 60 * 24
    api_token_minutes: int = 60 * 24 * 30
    password_min_length: int = 8
    password_max_length: int = 128

    # Commerce / safety -----------------------------------------------------
    confirmation_ttl_seconds: int = 300
    high_value_threshold: int = 2000
    simulator_step_seconds: float = 30.0
    max_line_quantity: int = 20
    max_cart_quantity: int = 50
    delivery_travel_minutes_per_km: float = 3.0
    confirmation_cleanup_seconds: int = 0

    # Optional LLM-assisted intent parsing. Deterministic code executes every
    # tool and every safety check regardless of this setting.
    llm_api_key: str | None = None
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-4o-mini"
    llm_timeout_seconds: float = 20.0

    # CORS ------------------------------------------------------------------
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000,http://localhost:8000,http://127.0.0.1:8000"

    # MCP transport security ------------------------------------------------
    # The MCP endpoint validates Host/Origin headers against localhost by
    # default (DNS-rebinding protection). When the app is served behind a
    # domain, reverse proxy or tunnel, list the public Host(s) here as a
    # comma-separated allowlist, e.g. "genie.example.com" or
    # "genie.example.com:8443". A bare host also allows any port. Origins are
    # scheme://host entries for browser-based MCP clients (usually optional).
    mcp_allowed_hosts: str = ""
    mcp_allowed_origins: str = ""
    # Automatically injected by Render into every service (e.g.
    # "twiggy-genie.onrender.com"). When present, it is added to the MCP
    # Host/Origin allowlist so the deployed /mcp endpoint works out of the box.
    render_external_hostname: str = ""

    @field_validator("database_url")
    @classmethod
    def _normalise_database_url(cls, value: str) -> str:
        value = value.strip()
        if value.startswith("postgres://"):
            value = "postgresql+psycopg://" + value[len("postgres://") :]
        elif value.startswith("postgresql://"):
            value = "postgresql+psycopg://" + value[len("postgresql://") :]
        return value

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def mcp_allowed_host_list(self) -> list[str]:
        hosts = [h.strip() for h in self.mcp_allowed_hosts.split(",") if h.strip()]
        render_host = self.render_external_hostname.strip().removeprefix("https://").removeprefix("http://").strip("/")
        if render_host and render_host not in hosts:
            hosts.append(render_host)
        return hosts

    @property
    def mcp_allowed_origin_list(self) -> list[str]:
        origins = [o.strip() for o in self.mcp_allowed_origins.split(",") if o.strip()]
        render_host = self.render_external_hostname.strip().removeprefix("https://").removeprefix("http://").strip("/")
        if render_host:
            render_origin = f"https://{render_host}"
            if render_origin not in origins:
                origins.append(render_origin)
        return origins

    @property
    def is_production(self) -> bool:
        return self.environment.lower() in {"production", "prod"}

    @property
    def sqlite_path(self) -> Path | None:
        if not self.database_url.startswith("sqlite"):
            return None
        raw = self.database_url.split("///", 1)[-1]
        if raw in {":memory:", ""}:
            return None
        p = Path(raw)
        if not p.is_absolute():
            p = (ROOT_DIR / p).resolve()
        return p


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
