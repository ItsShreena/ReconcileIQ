from __future__ import annotations

import json
from collections.abc import Sequence

DEFAULT_CORS_ORIGINS: tuple[str, ...] = (
    "http://localhost:3000",
    "http://127.0.0.1:3000",
)


def parse_cors_origins(raw: str | Sequence[str] | None) -> list[str]:
    """Parse environment-configured CORS origins without allowing wildcard credentials."""
    if raw is None:
        return list(DEFAULT_CORS_ORIGINS)

    items: list[str]
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return list(DEFAULT_CORS_ORIGINS)
        if stripped.startswith("["):
            parsed = json.loads(stripped)
            if not isinstance(parsed, list) or not all(isinstance(v, str) for v in parsed):
                raise ValueError("CORS_ORIGINS JSON value must be a list of origin strings.")
            items = list(parsed)
        else:
            items = stripped.split(",")
    else:
        items = [str(item) for item in raw]

    normalized: list[str] = []
    seen: set[str] = set()
    for item in items:
        origin = item.strip().rstrip("/")
        if not origin:
            continue
        if origin == "*":
            raise ValueError("Wildcard '*' is not permitted in CORS_ORIGINS when credentials are enabled.")
        if origin not in seen:
            seen.add(origin)
            normalized.append(origin)

    return normalized or list(DEFAULT_CORS_ORIGINS)
