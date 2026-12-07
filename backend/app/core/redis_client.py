from __future__ import annotations

import logging
import threading
from typing import Any

logger = logging.getLogger(__name__)

_pool_lock = threading.Lock()
# Cache key: (redis_url, timeout_seconds, max_connections) -> (ConnectionPool, Redis client)
_redis_clients: dict[tuple[str, float, int], tuple[Any, Any]] = {}


def get_redis_client(
    redis_url: str,
    *,
    timeout_seconds: float = 5.0,
    max_connections: int = 20,
) -> Any:
    """Return a shared, bounded-pool Redis client keyed by URL, timeout, and pool cap."""
    import redis

    key = (redis_url, float(timeout_seconds), max(1, int(max_connections)))
    with _pool_lock:
        cached = _redis_clients.get(key)
        if cached is not None:
            return cached[1]

        pool = redis.ConnectionPool.from_url(
            redis_url,
            decode_responses=True,
            max_connections=key[2],
            socket_connect_timeout=key[1],
            socket_timeout=key[1],
            health_check_interval=30,
        )
        client = redis.Redis(connection_pool=pool)
        _redis_clients[key] = (pool, client)
        return client


def close_redis_clients() -> int:
    """Close all shared Redis clients and disconnect their underlying connection pools."""
    with _pool_lock:
        entries = list(_redis_clients.values())
        _redis_clients.clear()

    closed = 0
    for pool, client in entries:
        closed += 1
        try:
            close_fn = getattr(client, "close", None)
            if callable(close_fn):
                close_fn()
        except Exception as exc:  # pragma: no cover - defensive shutdown cleanup
            logger.debug("Ignoring error closing Redis client during shutdown: %s", exc)
        try:
            disconnect_fn = getattr(pool, "disconnect", None)
            if callable(disconnect_fn):
                disconnect_fn(inuse_connections=True)
        except Exception as exc:  # pragma: no cover - defensive shutdown cleanup
            logger.debug("Ignoring error disconnecting Redis pool during shutdown: %s", exc)
    return closed
