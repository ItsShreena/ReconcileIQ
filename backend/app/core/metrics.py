from __future__ import annotations

import os
import threading
from http.server import ThreadingHTTPServer
from typing import Any

try:
    from prometheus_client import (  # type: ignore[import-not-found]
        CONTENT_TYPE_LATEST,
        CollectorRegistry,
        Counter,
        Gauge,
        Histogram,
        generate_latest,
        multiprocess,
    )
    from prometheus_client.exposition import MetricsHandler  # type: ignore[import-not-found]

    PROMETHEUS_CLIENT_AVAILABLE = True
except ImportError:  # pragma: no cover - absent only in minimal stdlib-only environments
    CONTENT_TYPE_LATEST = "text/plain; version=0.0.4; charset=utf-8"
    CollectorRegistry = None  # type: ignore[assignment,misc]
    Counter = None  # type: ignore[assignment,misc]
    Gauge = None  # type: ignore[assignment,misc]
    Histogram = None  # type: ignore[assignment,misc]
    generate_latest = None  # type: ignore[assignment]
    multiprocess = None  # type: ignore[assignment]
    MetricsHandler = None  # type: ignore[assignment,misc]
    PROMETHEUS_CLIENT_AVAILABLE = False

_ALLOWED_HTTP_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"})
_ALLOWED_STAGES = frozenset(
    {"stage_1_exact", "stage_2_amount_date", "stage_3_fuzzy", "stage_4_ai", "manual"}
)
_ALLOWED_DECISION_OUTCOMES = frozenset(
    {"auto_matched", "needs_review", "ai_suggested", "unmatched", "confirmed", "rejected"}
)
_ALLOWED_IMPORT_SOURCES = frozenset({"bank_statement", "ledger"})
_ALLOWED_IMPORT_ERROR_CATEGORIES = frozenset(
    {
        "invalid_extension",
        "unsupported_content_type",
        "file_too_large",
        "invalid_mapping",
        "csv_validation",
        "duplicate_import",
        "explicit_id_conflict",
        "storage_error",
        "unexpected_error",
    }
)
_ALLOWED_CELERY_TASKS = frozenset(
    {"reconcileiq.run_reconciliation", "reconcileiq.run_ai_assisted_matching"}
)
_ALLOWED_CELERY_OUTCOMES = frozenset({"succeeded", "failed", "retried", "duplicate_skipped"})

_DURATION_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)
_LONG_JOB_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0, 180.0, 360.0)

_worker_server_lock = threading.Lock()
_worker_metrics_server: ThreadingHTTPServer | None = None


def _is_metrics_enabled() -> bool:
    try:
        from app.core.config import get_settings

        return bool(get_settings().METRICS_ENABLED)
    except Exception:
        raw = os.environ.get("METRICS_ENABLED", "true").strip().lower()
        return raw not in {"0", "false", "no", "off"}


def _is_multiprocess_mode() -> bool:
    return bool(os.environ.get("PROMETHEUS_MULTIPROC_DIR", "").strip())


def normalize_http_method(method: str | None) -> str:
    upper = (method or "").strip().upper()
    return upper if upper in _ALLOWED_HTTP_METHODS else "OTHER"


def normalize_route_template(route_template: str | None) -> str:
    if not route_template or not route_template.strip():
        return "unmatched"
    cleaned = route_template.strip()
    if not cleaned.startswith("/") and cleaned != "middleware_rejected":
        return "unmatched"
    return cleaned[:120]


def normalize_celery_task_name(task_name: str | None) -> str:
    cleaned = (task_name or "").strip()
    return cleaned if cleaned in _ALLOWED_CELERY_TASKS else "other"


if PROMETHEUS_CLIENT_AVAILABLE:
    METRICS_REGISTRY = CollectorRegistry()

    HTTP_REQUESTS_TOTAL = Counter(
        "reconcileiq_http_requests_total",
        "Total HTTP requests handled by FastAPI using bounded route templates.",
        labelnames=("method", "route", "status_code"),
        registry=METRICS_REGISTRY,
    )
    HTTP_REQUEST_DURATION_SECONDS = Histogram(
        "reconcileiq_http_request_duration_seconds",
        "HTTP request duration in seconds.",
        labelnames=("method", "route"),
        buckets=_DURATION_BUCKETS,
        registry=METRICS_REGISTRY,
    )
    HTTP_REQUESTS_IN_PROGRESS = Gauge(
        "reconcileiq_http_requests_in_progress",
        "HTTP requests currently in progress.",
        labelnames=("method",),
        multiprocess_mode="livesum",
        registry=METRICS_REGISTRY,
    )

    RECONCILIATION_RUNS_TOTAL = Counter(
        "reconcileiq_reconciliation_runs_total",
        "Completed or failed reconciliation pipeline runs by stage group.",
        labelnames=("stage_group", "status"),
        registry=METRICS_REGISTRY,
    )
    RECONCILIATION_RUN_DURATION_SECONDS = Histogram(
        "reconcileiq_reconciliation_run_duration_seconds",
        "Reconciliation execution duration in seconds.",
        labelnames=("stage_group", "status"),
        buckets=_LONG_JOB_BUCKETS,
        registry=METRICS_REGISTRY,
    )
    MATCHING_DECISIONS_TOTAL = Counter(
        "reconcileiq_matching_decisions_total",
        "Matching outcomes recorded by pipeline stage.",
        labelnames=("match_stage", "outcome"),
        registry=METRICS_REGISTRY,
    )

    IMPORTS_TOTAL = Counter(
        "reconcileiq_imports_total",
        "CSV import attempts by source type and outcome.",
        labelnames=("source_type", "outcome"),
        registry=METRICS_REGISTRY,
    )
    IMPORT_DURATION_SECONDS = Histogram(
        "reconcileiq_import_duration_seconds",
        "CSV import processing duration in seconds.",
        labelnames=("source_type", "outcome"),
        buckets=_DURATION_BUCKETS + (30.0, 60.0),
        registry=METRICS_REGISTRY,
    )
    IMPORT_FAILURES_TOTAL = Counter(
        "reconcileiq_import_failures_total",
        "CSV import failures categorized by bounded error type.",
        labelnames=("source_type", "error_category"),
        registry=METRICS_REGISTRY,
    )

    CELERY_TASKS_STARTED_TOTAL = Counter(
        "reconcileiq_celery_tasks_started_total",
        "Celery tasks started by task name.",
        labelnames=("task_name",),
        registry=METRICS_REGISTRY,
    )
    CELERY_TASKS_TOTAL = Counter(
        "reconcileiq_celery_tasks_total",
        "Celery tasks reaching a terminal or retry outcome.",
        labelnames=("task_name", "outcome"),
        registry=METRICS_REGISTRY,
    )
    CELERY_TASK_DURATION_SECONDS = Histogram(
        "reconcileiq_celery_task_duration_seconds",
        "Celery task execution duration in seconds.",
        labelnames=("task_name", "outcome"),
        buckets=_LONG_JOB_BUCKETS,
        registry=METRICS_REGISTRY,
    )
    CELERY_TASKS_IN_PROGRESS = Gauge(
        "reconcileiq_celery_tasks_in_progress",
        "Celery tasks currently executing.",
        labelnames=("task_name",),
        multiprocess_mode="livesum",
        registry=METRICS_REGISTRY,
    )

    READINESS_PROBES_TOTAL = Counter(
        "reconcileiq_readiness_probes_total",
        "Readiness probe evaluations by dependency and outcome.",
        labelnames=("component", "outcome"),
        registry=METRICS_REGISTRY,
    )
    READINESS_PROBE_LATENCY_SECONDS = Histogram(
        "reconcileiq_readiness_probe_latency_seconds",
        "Readiness probe round-trip latency in seconds.",
        labelnames=("component",),
        buckets=_DURATION_BUCKETS,
        registry=METRICS_REGISTRY,
    )
else:  # pragma: no cover
    METRICS_REGISTRY = None  # type: ignore[assignment]


def track_http_in_progress(method: str, delta: int) -> None:
    if not PROMETHEUS_CLIENT_AVAILABLE or not _is_metrics_enabled():
        return
    m = normalize_http_method(method)
    gauge = HTTP_REQUESTS_IN_PROGRESS.labels(method=m)
    if delta >= 0:
        gauge.inc(delta)
    else:
        gauge.dec(abs(delta))


def record_http_request(
    *,
    method: str,
    route: str,
    status_code: int,
    duration_seconds: float,
) -> None:
    if not PROMETHEUS_CLIENT_AVAILABLE or not _is_metrics_enabled():
        return
    m = normalize_http_method(method)
    r = normalize_route_template(route)
    HTTP_REQUESTS_TOTAL.labels(method=m, route=r, status_code=str(int(status_code))).inc()
    HTTP_REQUEST_DURATION_SECONDS.labels(method=m, route=r).observe(max(0.0, duration_seconds))


def record_reconciliation_run(
    *,
    stage_group: str,
    status: str,
    duration_seconds: float,
) -> None:
    if not PROMETHEUS_CLIENT_AVAILABLE or not _is_metrics_enabled():
        return
    safe_group = stage_group if stage_group in {"deterministic", "ai_stage4"} else "deterministic"
    safe_status = status if status in {"completed", "failed"} else "failed"
    RECONCILIATION_RUNS_TOTAL.labels(stage_group=safe_group, status=safe_status).inc()
    RECONCILIATION_RUN_DURATION_SECONDS.labels(
        stage_group=safe_group, status=safe_status
    ).observe(max(0.0, duration_seconds))


def record_matching_decision(*, match_stage: str, outcome: str) -> None:
    if not PROMETHEUS_CLIENT_AVAILABLE or not _is_metrics_enabled():
        return
    if match_stage not in _ALLOWED_STAGES or outcome not in _ALLOWED_DECISION_OUTCOMES:
        return
    MATCHING_DECISIONS_TOTAL.labels(match_stage=match_stage, outcome=outcome).inc()


def record_import_result(
    *,
    source_type: str,
    outcome: str,
    duration_seconds: float,
    error_category: str | None = None,
) -> None:
    if not PROMETHEUS_CLIENT_AVAILABLE or not _is_metrics_enabled():
        return
    safe_source = source_type if source_type in _ALLOWED_IMPORT_SOURCES else "unknown"
    safe_outcome = "completed" if outcome == "completed" else "failed"
    IMPORTS_TOTAL.labels(source_type=safe_source, outcome=safe_outcome).inc()
    IMPORT_DURATION_SECONDS.labels(source_type=safe_source, outcome=safe_outcome).observe(
        max(0.0, duration_seconds)
    )
    if safe_outcome == "failed":
        safe_err = (
            error_category
            if error_category in _ALLOWED_IMPORT_ERROR_CATEGORIES
            else "unexpected_error"
        )
        IMPORT_FAILURES_TOTAL.labels(source_type=safe_source, error_category=safe_err).inc()


def record_celery_task_started(task_name: str | None) -> None:
    if not PROMETHEUS_CLIENT_AVAILABLE or not _is_metrics_enabled():
        return
    safe_task = normalize_celery_task_name(task_name)
    CELERY_TASKS_STARTED_TOTAL.labels(task_name=safe_task).inc()
    CELERY_TASKS_IN_PROGRESS.labels(task_name=safe_task).inc()


def record_celery_task_finished(
    *,
    task_name: str | None,
    outcome: str,
    duration_seconds: float | None = None,
    decrement_in_progress: bool = True,
) -> None:
    if not PROMETHEUS_CLIENT_AVAILABLE or not _is_metrics_enabled():
        return
    safe_task = normalize_celery_task_name(task_name)
    safe_outcome = outcome if outcome in _ALLOWED_CELERY_OUTCOMES else "failed"
    CELERY_TASKS_TOTAL.labels(task_name=safe_task, outcome=safe_outcome).inc()
    if duration_seconds is not None:
        CELERY_TASK_DURATION_SECONDS.labels(
            task_name=safe_task, outcome=safe_outcome
        ).observe(max(0.0, duration_seconds))
    if decrement_in_progress:
        CELERY_TASKS_IN_PROGRESS.labels(task_name=safe_task).dec()


def record_readiness_probe(
    component: str,
    *,
    healthy: bool,
    latency_ms: float | None,
) -> None:
    if not PROMETHEUS_CLIENT_AVAILABLE or not _is_metrics_enabled():
        return
    safe_comp = component if component in {"database", "redis"} else "other"
    READINESS_PROBES_TOTAL.labels(
        component=safe_comp,
        outcome="healthy" if healthy else "degraded",
    ).inc()
    if latency_ms is not None:
        READINESS_PROBE_LATENCY_SECONDS.labels(component=safe_comp).observe(
            max(0.0, latency_ms / 1000.0)
        )


def mark_multiprocess_worker_dead(pid: int | None = None) -> None:
    if not PROMETHEUS_CLIENT_AVAILABLE or not _is_multiprocess_mode():
        return
    multiprocess.mark_process_dead(pid or os.getpid())


def render_prometheus_metrics() -> tuple[bytes, str]:
    if not PROMETHEUS_CLIENT_AVAILABLE:
        return b"", CONTENT_TYPE_LATEST
    if _is_multiprocess_mode():
        registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(registry)
        return generate_latest(registry), CONTENT_TYPE_LATEST
    return generate_latest(METRICS_REGISTRY), CONTENT_TYPE_LATEST


def start_worker_metrics_http_server(port: int = 9100) -> bool:
    """Start internal HTTP server exposing multiprocess Celery Prometheus metrics."""
    global _worker_metrics_server
    if not PROMETHEUS_CLIENT_AVAILABLE or not _is_metrics_enabled():
        return False

    with _worker_server_lock:
        if _worker_metrics_server is not None:
            return True

        class _WorkerMetricsHandler(MetricsHandler):
            def do_GET(self) -> None:  # noqa: N802
                if self.path.split("?", 1)[0] != "/metrics":
                    self.send_response(404)
                    self.end_headers()
                    return
                payload, content_type = render_prometheus_metrics()
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, format: str, *args: Any) -> None:
                return

        server = ThreadingHTTPServer(("0.0.0.0", port), _WorkerMetricsHandler)
        thread = threading.Thread(
            target=server.serve_forever,
            name="celery-prometheus-metrics",
            daemon=True,
        )
        thread.start()
        _worker_metrics_server = server
        return True
