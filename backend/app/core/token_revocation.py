from __future__ import annotations

import logging
import threading
import time
from collections.abc import Mapping

from app.core.config import get_settings
from app.core.redis_client import get_redis_client

logger = logging.getLogger(__name__)

_KEY_PREFIX = "reconcileiq:revoked_jti:"
_mem_lock = threading.Lock()
_mem_revoked: dict[str, float] = {}


def _prune_expired_memory(now_ts: float) -> None:
    expired = [k for k, exp_ts in _mem_revoked.items() if exp_ts <= now_ts]
    for k in expired:
        _mem_revoked.pop(k, None)


def clear_in_memory_revocations() -> None:
    with _mem_lock:
        _mem_revoked.clear()


def revoke_token_jti(jti: str, exp_timestamp: int | float) -> None:
    """Persist a revoked JWT identifier until its natural expiration."""
    clean_jti = (jti or "").strip()
    if not clean_jti:
        return

    now_ts = time.time()
    ttl_seconds = max(1, int(exp_timestamp - now_ts) + 5)

    settings = get_settings()
    if settings.REDIS_URL:
        try:
            client = get_redis_client(
                settings.REDIS_URL,
                timeout_seconds=settings.REDIS_SOCKET_TIMEOUT_SECONDS,
                max_connections=settings.REDIS_MAX_CONNECTIONS,
            )
            client.setex(f"{_KEY_PREFIX}{clean_jti}", ttl_seconds, "1")
            return
        except Exception as exc:  # pragma: no cover - relies on live Redis failure
            if settings.is_deployed_environment:
                raise RuntimeError("Redis token revocation store unavailable.") from exc
            logger.warning("Redis revocation store unavailable; using process memory fallback: %s", exc)

    with _mem_lock:
        _prune_expired_memory(now_ts)
        _mem_revoked[clean_jti] = float(exp_timestamp)


def is_token_jti_revoked(jti: str | None) -> bool:
    """Return True when the JWT jti has been explicitly revoked."""
    clean_jti = (jti or "").strip()
    if not clean_jti:
        return False

    settings = get_settings()
    if settings.REDIS_URL:
        try:
            client = get_redis_client(
                settings.REDIS_URL,
                timeout_seconds=settings.REDIS_SOCKET_TIMEOUT_SECONDS,
                max_connections=settings.REDIS_MAX_CONNECTIONS,
            )
            return bool(client.exists(f"{_KEY_PREFIX}{clean_jti}"))
        except Exception as exc:  # pragma: no cover - relies on live Redis failure
            if settings.is_deployed_environment:
                logger.error("Redis revocation check failed closed in deployed environment: %s", exc)
                return True
            logger.warning("Redis revocation check failed in non-deployed mode; checking memory: %s", exc)

    now_ts = time.time()
    with _mem_lock:
        _prune_expired_memory(now_ts)
        exp_ts = _mem_revoked.get(clean_jti)
        return exp_ts is not None and exp_ts > now_ts


def extract_jti_and_exp(payload: Mapping[str, object]) -> tuple[str, int]:
    jti = str(payload.get("jti") or "").strip()
    exp_raw = payload.get("exp")
    if not jti or not isinstance(exp_raw, (int, float, str)):
        raise ValueError("JWT payload is missing required jti or exp claim.")
    return jti, int(exp_raw)
