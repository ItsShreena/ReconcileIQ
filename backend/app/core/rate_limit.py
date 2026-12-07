from __future__ import annotations

import ipaddress
import logging
import math
import threading
import time
from dataclasses import dataclass
from typing import Literal

from fastapi import HTTPException, Request, status

from app.core.config import get_settings
from app.core.redis_client import get_redis_client

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RateLimitResult:
    allowed: bool
    limit: int
    remaining: int
    retry_after_seconds: int


_mem_lock = threading.Lock()
# bucket_key -> (window_id, count)
_mem_counters: dict[str, tuple[int, int]] = {}


def clear_in_memory_rate_limits() -> None:
    with _mem_lock:
        _mem_counters.clear()


def _check_memory_limit(key: str, *, limit: int, window_seconds: int) -> RateLimitResult:
    now = time.time()
    window_id = int(now // window_seconds)
    reset_in = max(1, int(math.ceil((window_id + 1) * window_seconds - now)))

    with _mem_lock:
        # Opportunistic bounded cleanup
        if len(_mem_counters) > 10_000:
            stale = [k for k, (wid, _) in _mem_counters.items() if wid < window_id - 1]
            for k in stale:
                _mem_counters.pop(k, None)

        prev_wid, prev_count = _mem_counters.get(key, (window_id, 0))
        count = (prev_count + 1) if prev_wid == window_id else 1
        _mem_counters[key] = (window_id, count)

    remaining = max(0, limit - count)
    return RateLimitResult(
        allowed=count <= limit,
        limit=limit,
        remaining=remaining,
        retry_after_seconds=0 if count <= limit else reset_in,
    )


def _check_redis_limit(
    redis_url: str,
    key: str,
    *,
    limit: int,
    window_seconds: int,
    timeout_seconds: float,
    max_connections: int,
) -> RateLimitResult:
    now = time.time()
    window_id = int(now // window_seconds)
    reset_in = max(1, int(math.ceil((window_id + 1) * window_seconds - now)))
    redis_key = f"reconcileiq:rl:{key}:{window_id}"

    client = get_redis_client(
        redis_url,
        timeout_seconds=timeout_seconds,
        max_connections=max_connections,
    )
    pipe = client.pipeline()
    pipe.incr(redis_key, 1)
    pipe.expire(redis_key, window_seconds + 5)
    count_raw, _ = pipe.execute()
    count = int(count_raw)
    remaining = max(0, limit - count)
    return RateLimitResult(
        allowed=count <= limit,
        limit=limit,
        remaining=remaining,
        retry_after_seconds=0 if count <= limit else reset_in,
    )


def check_rate_limit(
    scope: str,
    subject: str,
    *,
    limit: int,
    window_seconds: int = 60,
) -> RateLimitResult:
    settings = get_settings()
    if not settings.RATE_LIMIT_ENABLED or limit <= 0:
        return RateLimitResult(allowed=True, limit=limit, remaining=limit, retry_after_seconds=0)

    bucket_key = f"{scope}:{subject}"
    if settings.REDIS_URL:
        try:
            return _check_redis_limit(
                settings.REDIS_URL,
                bucket_key,
                limit=limit,
                window_seconds=window_seconds,
                timeout_seconds=settings.REDIS_SOCKET_TIMEOUT_SECONDS,
                max_connections=settings.REDIS_MAX_CONNECTIONS,
            )
        except Exception as exc:  # pragma: no cover - relies on live Redis outage
            if settings.is_deployed_environment and not settings.RATE_LIMIT_FAIL_OPEN:
                logger.error("Redis rate limiter failed closed for %s: %s", scope, exc)
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Rate limiting backend is temporarily unavailable.",
                ) from exc
            logger.warning("Redis rate limiter unavailable (%s); falling back to local memory.", exc)

    return _check_memory_limit(bucket_key, limit=limit, window_seconds=window_seconds)


def _parse_ip_address(raw: str | None) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    candidate = (raw or "").strip()
    if not candidate:
        return None
    if candidate.startswith("[") and "]" in candidate:
        candidate = candidate[1 : candidate.index("]")]
    elif candidate.count(":") == 1 and "." in candidate:
        candidate = candidate.split(":", 1)[0]
    try:
        return ipaddress.ip_address(candidate)
    except ValueError:
        return None


def _is_trusted_proxy_ip(
    ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address | None,
    trusted_networks: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...],
) -> bool:
    if ip_obj is None:
        return False
    return any(ip_obj in net for net in trusted_networks)


def extract_client_ip(request: Request) -> str:
    """Resolve client IP safely without allowing untrusted X-Forwarded-For spoofing.

    Forwarding headers (`X-Forwarded-For`, `X-Real-IP`) are consulted ONLY when the
    immediate TCP peer (`request.client.host`) belongs to `settings.trusted_proxy_networks`.
    When trusted, `X-Forwarded-For` is walked right-to-left skipping trusted proxy hops so
    leftmost attacker-injected headers cannot bypass IP rate limits.
    """
    peer_host = (request.client.host or "").strip() if request.client and request.client.host else ""
    if not peer_host:
        return "unknown"

    peer_ip = _parse_ip_address(peer_host)
    trusted_networks = get_settings().trusted_proxy_networks

    if not _is_trusted_proxy_ip(peer_ip, trusted_networks):
        return (str(peer_ip) if peer_ip is not None else peer_host)[:64]

    forwarded = request.headers.get("X-Forwarded-For", "").strip()
    if forwarded:
        rightmost_trusted_valid: str | None = None
        for raw_hop in reversed(forwarded.split(",")):
            hop_ip = _parse_ip_address(raw_hop)
            if hop_ip is None:
                continue
            if not _is_trusted_proxy_ip(hop_ip, trusted_networks):
                return str(hop_ip)[:64]
            if rightmost_trusted_valid is None:
                rightmost_trusted_valid = str(hop_ip)
        if rightmost_trusted_valid is not None:
            return rightmost_trusted_valid[:64]

    real_ip = _parse_ip_address(request.headers.get("X-Real-IP"))
    if real_ip is not None:
        return str(real_ip)[:64]

    return (str(peer_ip) if peer_ip is not None else peer_host)[:64]


def rate_limit_by_ip(
    *,
    scope: str,
    limit_setting: Literal["RATE_LIMIT_AUTH_PER_MINUTE", "RATE_LIMIT_AI_PER_MINUTE"] = "RATE_LIMIT_AUTH_PER_MINUTE",
    window_seconds: int = 60,
):
    """FastAPI dependency enforcing per-client-IP rate limits on sensitive endpoints."""

    def _dependency(request: Request) -> None:
        settings = get_settings()
        limit = int(getattr(settings, limit_setting))
        client_ip = extract_client_ip(request)
        result = check_rate_limit(scope, client_ip, limit=limit, window_seconds=window_seconds)
        if not result.allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Rate limit exceeded for {scope}. Retry after {result.retry_after_seconds}s.",
                headers={
                    "Retry-After": str(result.retry_after_seconds),
                    "X-RateLimit-Limit": str(result.limit),
                    "X-RateLimit-Remaining": "0",
                },
            )

    return _dependency
