"""Application settings, loaded from environment variables (and an optional .env file).

Nothing here is a secret by default: every key, password and token comes from the environment.
"""

from __future__ import annotations

import tempfile
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Refused when APP_ENV=production (see _checks).
DEV_JWT_SECRET = "dev-only-insecure-secret-change-me-0123456789"  # noqa: S105

AIProviderName = Literal["auto", "none", "openai", "anthropic", "gemini"]
MB = 1024 * 1024


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "DataPilot AI"
    app_env: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"
    run_migrations_on_start: bool = False

    # Database
    database_url: str = "postgresql+psycopg://datapilot:datapilot@127.0.0.1:5464/datapilot"
    db_pool_size: int = 5
    db_max_overflow: int = 5

    # Auth
    jwt_secret_key: str = DEV_JWT_SECRET
    access_token_minutes: int = 15
    refresh_token_days: int = 14
    registration_enabled: bool = True
    cookie_secure: bool | None = None

    # URLs / CORS
    frontend_url: str = "http://localhost:5173"
    backend_url: str = "http://localhost:8000"
    cors_origins: str = ""
    frontend_dist: str | None = None
    render_external_url: str | None = None

    # Private file storage for original uploads and processed versions.
    #   local    - a directory; use a persistent volume in containers
    #   database - PostgreSQL (durable wherever the database is; suits small free-tier deployments)
    #   s3       - any private S3-compatible bucket (needs the optional `s3` extra)
    storage_backend: Literal["local", "database", "s3"] = "local"
    storage_dir: str = "./data/storage"
    s3_bucket: str | None = None
    s3_prefix: str = "datapilot/"
    s3_region: str | None = None
    s3_endpoint_url: str | None = None
    s3_access_key_id: str | None = None
    s3_secret_access_key: str | None = None
    # Scratch space: temporary parse files and a bounded cache of Parquet files. Safe to lose at any time.
    work_dir: str = Field(default_factory=lambda: str(Path(tempfile.gettempdir()) / "datapilot"))
    cache_max_mb: int = 500

    # Upload and processing limits (resource-exhaustion protection)
    max_upload_mb: int = Field(default=50, ge=1, le=1024)
    max_rows: int = Field(default=2_000_000, ge=1)
    max_columns: int = Field(default=300, ge=1, le=2000)
    max_cell_chars: int = Field(default=100_000, ge=100)
    max_xlsx_uncompressed_mb: int = 400
    import_timeout_seconds: int = 600
    max_concurrent_queries: int = Field(default=3, ge=1)
    max_transform_steps: int = 20
    max_versions_per_dataset: int = 30

    # AI. "auto" uses the first provider with a key; "none" disables AI.
    ai_provider: AIProviderName = "auto"
    openai_api_key: str | None = None
    openai_model: str = "gpt-4.1-mini"
    anthropic_api_key: str | None = None
    anthropic_model: str = "claude-opus-5-5"
    anthropic_refusal_fallback: bool = True
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-2.5-flash"
    ai_timeout_seconds: float = 90.0
    ai_max_retries: int = 2
    ai_max_output_tokens: int = 8000
    ai_max_context_chars: int = 40_000

    # Usage limits (per workspace)
    max_datasets_per_workspace: int = 50
    max_storage_mb_per_workspace: int = 2048
    max_members_per_workspace: int = 20
    uploads_per_day_per_workspace: int = 50
    reports_per_day_per_workspace: int = 30
    ai_requests_per_day_per_workspace: int = 60
    max_active_jobs_per_workspace: int = 5

    # Background worker. EMBEDDED_WORKER runs it in threads of the web process (single-container
    # deployments); set it to false and run `python -m app.worker` for a dedicated worker.
    embedded_worker: bool = True
    worker_poll_seconds: float = 1.0
    worker_concurrency: int = Field(default=1, ge=1, le=16)
    job_max_attempts: int = 3
    job_stale_minutes: int = 5

    rate_limit_enabled: bool = True

    @field_validator("database_url")
    @classmethod
    def _normalise_db_url(cls, value: str) -> str:
        for prefix in ("postgres://", "postgresql://"):
            if value.startswith(prefix):
                return "postgresql+psycopg://" + value[len(prefix) :]
        return value

    @model_validator(mode="after")
    def _render_defaults(self) -> Settings:
        if self.render_external_url:
            url = self.render_external_url.rstrip("/")
            if "frontend_url" not in self.model_fields_set:
                self.frontend_url = url
            if "backend_url" not in self.model_fields_set:
                self.backend_url = url
        return self

    @model_validator(mode="after")
    def _checks(self) -> Settings:
        if self.app_env == "production":
            if self.jwt_secret_key == DEV_JWT_SECRET or len(self.jwt_secret_key) < 32:
                raise ValueError("JWT_SECRET_KEY must be set to a random value of at least 32 characters")
        if self.storage_backend == "s3" and not self.s3_bucket:
            raise ValueError("STORAGE_BACKEND=s3 needs S3_BUCKET")
        return self

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def secure_cookies(self) -> bool:
        if self.cookie_secure is not None:
            return self.cookie_secure
        return self.is_production or self.backend_url.startswith("https://")

    @property
    def allowed_origins(self) -> list[str]:
        origins = {self.frontend_url.rstrip("/")}
        origins.update(o.strip().rstrip("/") for o in self.cors_origins.split(",") if o.strip())
        return sorted(o for o in origins if o)

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * MB


@lru_cache
def get_settings() -> Settings:
    return Settings()
