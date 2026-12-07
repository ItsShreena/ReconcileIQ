from __future__ import annotations

import contextvars
import json
import logging
import re
import sys
from datetime import datetime, timezone
from typing import Any

request_id_ctx: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "reconcileiq_request_id", default=None
)
celery_task_id_ctx: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "reconcileiq_celery_task_id", default=None
)
workspace_id_ctx: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "reconcileiq_workspace_id", default=None
)

_URL_CREDENTIALS_RE = re.compile(
    r"((?:postgres(?:ql)?(?:\+[a-z0-9_]+)?|rediss?)://[^:/\s]*:)([^@\s]+)(@)",
    re.IGNORECASE,
)
_BEARER_TOKEN_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9\-_]+\.[A-Za-z0-9\-_]+\.[A-Za-z0-9\-_]+")
_GOOGLE_API_KEY_RE = re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}\b")
_SECRET_KV_RE = re.compile(
    r"(?i)((?:password|passwd|secret|jwt_secret_key|gemini_api_key|access_token|refresh_token|authorization)"
    r"\s*[=:]\s*)(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)"
)


def redact_sensitive_text(text: str) -> str:
    """Scrub URLs with credentials, Bearer JWTs, API keys, and secret assignments."""
    if not text:
        return text
    redacted = _URL_CREDENTIALS_RE.sub(r"\1***REDACTED***\3", text)
    redacted = _BEARER_TOKEN_RE.sub(r"\1***REDACTED***", redacted)
    redacted = _GOOGLE_API_KEY_RE.sub("***REDACTED_API_KEY***", redacted)
    redacted = _SECRET_KV_RE.sub(r"\1***REDACTED***", redacted)
    return redacted


class SensitiveDataFilter(logging.Filter):
    """Logging filter that injects correlation context and redacts credentials."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = getattr(record, "request_id", None) or request_id_ctx.get()
        record.celery_task_id = getattr(record, "celery_task_id", None) or celery_task_id_ctx.get()
        record.workspace_id = getattr(record, "workspace_id", None) or workspace_id_ctx.get()

        try:
            rendered = record.getMessage()
        except Exception:
            rendered = str(record.msg)
        record.msg = redact_sensitive_text(rendered)
        record.args = ()
        return True


class JsonLogFormatter(logging.Formatter):
    """Structured single-line JSON log formatter for container and JSON log aggregation."""

    _RESERVED = {
        "name",
        "msg",
        "args",
        "levelname",
        "levelno",
        "pathname",
        "filename",
        "module",
        "exc_info",
        "exc_text",
        "stack_info",
        "lineno",
        "funcName",
        "created",
        "msecs",
        "relativeCreated",
        "thread",
        "threadName",
        "processName",
        "process",
        "taskName",
        "request_id",
        "celery_task_id",
        "workspace_id",
    }

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_sensitive_text(record.getMessage()),
        }
        request_id = getattr(record, "request_id", None) or request_id_ctx.get()
        celery_task_id = getattr(record, "celery_task_id", None) or celery_task_id_ctx.get()
        workspace_id = getattr(record, "workspace_id", None) or workspace_id_ctx.get()

        if request_id:
            payload["request_id"] = request_id
        if celery_task_id:
            payload["celery_task_id"] = celery_task_id
        if workspace_id:
            payload["workspace_id"] = workspace_id

        for key, value in record.__dict__.items():
            if key in self._RESERVED or key.startswith("_"):
                continue
            if isinstance(value, str):
                payload[key] = redact_sensitive_text(value)
            elif isinstance(value, (int, float, bool)) or value is None:
                payload[key] = value
            else:
                payload[key] = redact_sensitive_text(str(value))

        if record.exc_info:
            payload["exception"] = redact_sensitive_text(self.formatException(record.exc_info))

        return json.dumps(payload, separators=(",", ":"), ensure_ascii=False)


def configure_logging(*, level: str = "INFO", use_json: bool = True) -> None:
    """Configure root logging with secret redaction and structured output."""
    root = logging.getLogger()
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    root.setLevel(numeric_level)

    formatter: logging.Formatter
    if use_json:
        formatter = JsonLogFormatter()
    else:
        formatter = logging.Formatter(
            "%(asctime)s %(levelname)s [%(name)s] req=%(request_id)s task=%(celery_task_id)s %(message)s"
        )

    redaction_filter = SensitiveDataFilter()

    if not root.handlers:
        stream_handler = logging.StreamHandler(sys.stdout)
        stream_handler.setFormatter(formatter)
        stream_handler.addFilter(redaction_filter)
        root.addHandler(stream_handler)
    else:
        for existing_handler in root.handlers:
            existing_handler.setFormatter(formatter)
            if not any(isinstance(f, SensitiveDataFilter) for f in existing_handler.filters):
                existing_handler.addFilter(redaction_filter)
