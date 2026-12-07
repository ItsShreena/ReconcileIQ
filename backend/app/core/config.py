from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal
from urllib.parse import urlparse

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.cors import DEFAULT_CORS_ORIGINS, parse_cors_origins

DEPLOYED_ENVIRONMENTS = frozenset({"production", "prod", "staging", "stage"})
_PLACEHOLDER_SECRET_MARKERS = ("local-", "changeme", "change-me", "replace-me", "default-secret")

DEFAULT_GEMINI_MODEL = "gemini-4-hydrogen"
SUPPORTED_GEMINI_MODELS = frozenset(
    {
        "gemini-4-hydrogen",
        "gemini-3.1-flash-lite",
        "gemini-4-neon",
        "gemini-4-argon",
        "gemini-4-carbon",
    }
)
DEPRECATED_GEMINI_MODELS = frozenset(
    {
        "gemini-1.5-flash",
        "gemini-1.5-pro",
        "gemini-pro",
        "gemini-2.0-flash",
        "gemini-2.0-pro",
        "gemini-2.0-flash-thinking",
    }
)
DEFAULT_TRUSTED_PROXY_CIDRS = "127.0.0.1/32,::1/128,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"


def normalize_gemini_model(raw: str | None) -> str:
    cleaned = (raw or "").strip()
    if cleaned.startswith("models/"):
        cleaned = cleaned[len("models/") :].strip()
    return cleaned or DEFAULT_GEMINI_MODEL


def parse_trusted_proxy_networks(
    raw: str | None,
) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    source = DEFAULT_TRUSTED_PROXY_CIDRS if raw is None else raw
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for part in source.split(","):
        token = part.strip()
        if not token:
            continue
        networks.append(ipaddress.ip_network(token, strict=False))
    return tuple(networks)


@dataclass(frozen=True)
class StartupValidationResult:
    valid: bool
    environment: str
    is_deployed: bool
    errors: tuple[str, ...]
    warnings: tuple[str, ...]


def parse_trusted_hosts(raw: str | None) -> list[str]:
    if raw is None or not raw.strip():
        return ["localhost", "127.0.0.1", "testserver"]
    hosts = [part.strip() for part in raw.split(",") if part.strip()]
    return hosts or ["localhost", "127.0.0.1", "testserver"]


class Settings(BaseSettings):
    """Server-side configuration loaded strictly from environment variables.

    Sensitive database, broker, JWT, and AI credentials remain unset (None) by default
    and must be injected through environment variables or a secure local .env file.
    """

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    APP_NAME: str = "ReconcileIQ API"
    APP_VERSION: str = "0.3.0"
    GIT_SHA: str = "unknown"
    BUILD_DATE: str = "unknown"
    API_V1_PREFIX: str = "/api/v1"
    ENVIRONMENT: str = "phase-1-unconfigured"
    CORS_ORIGINS: str = ",".join(DEFAULT_CORS_ORIGINS)
    TRUSTED_HOSTS: str = "localhost,127.0.0.1,testserver"
    TRUSTED_PROXY_CIDRS: str = DEFAULT_TRUSTED_PROXY_CIDRS

    # Logging & Observability
    LOG_LEVEL: str = "INFO"
    LOG_JSON: bool = True
    METRICS_ENABLED: bool = True
    WORKER_METRICS_PORT: int = 9100

    # PostgreSQL + SQLAlchemy pooling / TLS
    DATABASE_URL: str | None = None
    DB_POOL_SIZE: int = 10
    DB_MAX_OVERFLOW: int = 20
    DB_POOL_TIMEOUT: int = 30
    DB_POOL_RECYCLE: int = 1800
    DB_SSL_MODE: str | None = None
    DB_SSL_ROOT_CERT: str | None = None

    # Redis & Celery
    REDIS_URL: str | None = None
    CELERY_BROKER_URL: str | None = None
    CELERY_RESULT_BACKEND: str | None = None
    REDIS_SOCKET_TIMEOUT_SECONDS: float = 5.0
    REDIS_MAX_CONNECTIONS: int = 20

    # Security & Auth
    JWT_SECRET_KEY: str | None = None
    JWT_ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 30
    REFRESH_TOKEN_EXPIRE_DAYS: int = 7
    RATE_LIMIT_ENABLED: bool = True
    RATE_LIMIT_AUTH_PER_MINUTE: int = 60
    RATE_LIMIT_AI_PER_MINUTE: int = 10
    RATE_LIMIT_FAIL_OPEN: bool = False

    # Ingestion & Request Limits
    MAX_CSV_UPLOAD_BYTES: int = 10 * 1024 * 1024  # 10 MB
    MAX_REQUEST_BODY_BYTES: int = 12 * 1024 * 1024  # 12 MB multipart/JSON cap

    # Local Artifact Storage & Governance
    STORAGE_BACKEND: Literal["local_memory", "local_filesystem"] = "local_memory"
    LOCAL_STORAGE_PATH: str = "./data/imports"
    IMPORT_RETENTION_DAYS: int = 2555  # 7-year financial audit retention policy

    # Server-Side Gemini Integration (never exposed to frontend)
    GEMINI_API_KEY: str | None = None
    GEMINI_MODEL: str = DEFAULT_GEMINI_MODEL
    GEMINI_TIMEOUT_SECONDS: float = 20.0
    GEMINI_MAX_RETRIES: int = 3
    GEMINI_MAX_REQUESTS_PER_RUN: int = 100
    AI_PROMPT_VERSION: str = "reconcileiq-stage4-v1"
    AI_SUGGESTED_THRESHOLD: str = "85.00"
    AI_REVIEW_THRESHOLD: str = "60.00"

    @field_validator("GEMINI_MODEL", mode="before")
    @classmethod
    def _clean_gemini_model(cls, value: object) -> str:
        if value is None:
            return DEFAULT_GEMINI_MODEL
        return normalize_gemini_model(str(value))

    @property
    def cors_origins_list(self) -> list[str]:
        return parse_cors_origins(self.CORS_ORIGINS)

    @property
    def trusted_hosts_list(self) -> list[str]:
        return parse_trusted_hosts(self.TRUSTED_HOSTS)

    @property
    def trusted_proxy_networks(self) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
        return parse_trusted_proxy_networks(self.TRUSTED_PROXY_CIDRS)

    @property
    def is_deployed_environment(self) -> bool:
        return self.ENVIRONMENT.strip().lower() in DEPLOYED_ENVIRONMENTS

    @property
    def is_database_configured(self) -> bool:
        return bool(self.DATABASE_URL)

    @property
    def is_worker_configured(self) -> bool:
        return bool(self.REDIS_URL and self.CELERY_BROKER_URL)

    @property
    def is_auth_configured(self) -> bool:
        return bool(self.JWT_SECRET_KEY)

    @property
    def is_gemini_configured(self) -> bool:
        return bool(self.GEMINI_API_KEY and self.GEMINI_API_KEY.strip())

    @property
    def is_gemini_model_deprecated(self) -> bool:
        return normalize_gemini_model(self.GEMINI_MODEL).lower() in DEPRECATED_GEMINI_MODELS

    @property
    def is_persistent_storage_configured(self) -> bool:
        return bool(
            self.STORAGE_BACKEND == "local_filesystem"
            and self.LOCAL_STORAGE_PATH
            and self.LOCAL_STORAGE_PATH.strip()
        )


def validate_startup_configuration(
    settings: Settings, *, raise_on_deployed_error: bool = False
) -> StartupValidationResult:
    """Validate runtime configuration safety, failing closed in staging/production."""
    errors: list[str] = []
    warnings: list[str] = []
    is_deployed = settings.is_deployed_environment

    try:
        origins = settings.cors_origins_list
    except ValueError as exc:
        errors.append(str(exc))
        origins = []

    try:
        settings.trusted_proxy_networks
    except ValueError as exc:
        errors.append(f"Invalid TRUSTED_PROXY_CIDRS entry: {exc}")

    hosts = settings.trusted_hosts_list

    if is_deployed:
        if not settings.DATABASE_URL or not settings.DATABASE_URL.strip():
            errors.append("DATABASE_URL must be configured in deployed environments.")
        else:
            parsed_db = urlparse(settings.DATABASE_URL)
            if not parsed_db.scheme.startswith("postgresql"):
                errors.append("DATABASE_URL must use a PostgreSQL dialect scheme.")
            host = (parsed_db.hostname or "").lower()
            if host and host not in {"localhost", "127.0.0.1", "::1"}:
                ssl_in_query = "sslmode=" in (parsed_db.query or "").lower()
                if not ssl_in_query and not settings.DB_SSL_MODE:
                    warnings.append(
                        "Remote PostgreSQL configured without DB_SSL_MODE or sslmode query parameter."
                    )

        if not settings.REDIS_URL or not settings.CELERY_BROKER_URL:
            errors.append("REDIS_URL and CELERY_BROKER_URL must be configured in deployed environments.")

        jwt_secret = (settings.JWT_SECRET_KEY or "").strip()
        if not jwt_secret:
            errors.append("JWT_SECRET_KEY must be configured in deployed environments.")
        else:
            if len(jwt_secret) < 32:
                errors.append("JWT_SECRET_KEY must be at least 32 characters in deployed environments.")
            lowered_jwt = jwt_secret.lower()
            if any(marker in lowered_jwt for marker in _PLACEHOLDER_SECRET_MARKERS):
                errors.append("JWT_SECRET_KEY appears to be a development placeholder secret.")

        if "*" in hosts:
            errors.append("TRUSTED_HOSTS wildcard '*' is forbidden in deployed environments.")

        if not origins or all(o.startswith("http://localhost") or o.startswith("http://127.0.0.1") for o in origins):
            warnings.append("CORS_ORIGINS only lists localhost origins in a deployed environment.")

        if settings.STORAGE_BACKEND == "local_memory":
            errors.append(
                "STORAGE_BACKEND='local_memory' is ephemeral and causes data loss in deployed environments; "
                "configure STORAGE_BACKEND='local_filesystem' with a persistent LOCAL_STORAGE_PATH."
            )
        elif settings.STORAGE_BACKEND == "local_filesystem" and not settings.is_persistent_storage_configured:
            errors.append("STORAGE_BACKEND='local_filesystem' requires a non-empty LOCAL_STORAGE_PATH.")
    else:
        if settings.STORAGE_BACKEND == "local_filesystem" and not settings.is_persistent_storage_configured:
            errors.append("STORAGE_BACKEND='local_filesystem' requires a non-empty LOCAL_STORAGE_PATH.")

    gemini_model = normalize_gemini_model(settings.GEMINI_MODEL)
    if gemini_model.lower() in DEPRECATED_GEMINI_MODELS:
        warnings.append(
            f"GEMINI_MODEL '{gemini_model}' is deprecated/unsupported; Stage 4 AI requires a supported model "
            f"such as '{DEFAULT_GEMINI_MODEL}' (deterministic reconciliation continues normally)."
        )
    elif gemini_model not in SUPPORTED_GEMINI_MODELS:
        warnings.append(
            f"GEMINI_MODEL '{gemini_model}' is not in verified defaults ({', '.join(sorted(SUPPORTED_GEMINI_MODELS))}); "
            "verify model availability before enabling Stage 4 AI."
        )

    if settings.GEMINI_MAX_REQUESTS_PER_RUN < 1 or settings.GEMINI_MAX_REQUESTS_PER_RUN > 1000:
        errors.append("GEMINI_MAX_REQUESTS_PER_RUN must be between 1 and 1000.")

    if settings.ACCESS_TOKEN_EXPIRE_MINUTES < 5 or settings.ACCESS_TOKEN_EXPIRE_MINUTES > 120:
        warnings.append("ACCESS_TOKEN_EXPIRE_MINUTES outside recommended 5-120 minute bounds.")

    result = StartupValidationResult(
        valid=len(errors) == 0,
        environment=settings.ENVIRONMENT,
        is_deployed=is_deployed,
        errors=tuple(errors),
        warnings=tuple(warnings),
    )

    if raise_on_deployed_error and is_deployed and not result.valid:
        raise RuntimeError(
            "Startup configuration validation failed: " + "; ".join(result.errors)
        )

    return result


@lru_cache
def get_settings() -> Settings:
    return Settings()
