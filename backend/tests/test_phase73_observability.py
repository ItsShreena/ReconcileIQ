"""Phase 7.3 self-hosted Prometheus & Grafana observability verification tests."""
from __future__ import annotations

import json
import os
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = REPO_ROOT / "backend"
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.core.metrics import (  # noqa: E402
    PROMETHEUS_CLIENT_AVAILABLE,
    mark_multiprocess_worker_dead,
    normalize_celery_task_name,
    normalize_http_method,
    normalize_route_template,
    record_celery_task_finished,
    record_celery_task_started,
    record_http_request,
    record_import_result,
    record_matching_decision,
    record_readiness_probe,
    record_reconciliation_run,
    render_prometheus_metrics,
)

try:  # pragma: no cover - optional only in minimal stdlib-only environments
    from fastapi.testclient import TestClient

    from app.core.config import get_settings
    from app.db.base import DatabaseProbeResult
    from app.main import create_app
    from app.workers.celery_app import (
        RedisProbeResult,
        _bind_worker_correlation_context,
        _complete_task_metrics,
        _record_task_failure_metrics,
        _record_task_retry_metrics,
        _record_task_success_metrics,
        mark_celery_task_duplicate_skipped,
    )

    FULL_BACKEND_AVAILABLE = True
except ImportError:  # pragma: no cover
    FULL_BACKEND_AVAILABLE = False


class Phase73ObservabilityConfigConsistencyTests(unittest.TestCase):
    """Static verification of Prometheus, Grafana, Nginx, and Compose wiring."""

    def test_nginx_blocks_public_metrics_endpoint(self) -> None:
        nginx_conf = (REPO_ROOT / "infrastructure" / "nginx" / "default.conf").read_text(
            encoding="utf-8"
        )
        self.assertRegex(
            nginx_conf,
            r"location\s*=\s*/metrics\s*\{[^}]*return\s+404\s*;",
        )
        # Ensure /metrics block appears before /api/ proxy block
        self.assertLess(nginx_conf.index("location = /metrics"), nginx_conf.index("location /api/"))

    def test_prometheus_targets_and_alert_rules_reference_valid_services_and_metrics(self) -> None:
        prom_yml = (
            REPO_ROOT / "infrastructure" / "monitoring" / "prometheus" / "prometheus.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("api:8000", prom_yml)
        self.assertIn("celery-worker:9100", prom_yml)
        self.assertIn("/etc/prometheus/alert_rules.yml", prom_yml)
        self.assertNotIn("0.0.0.0", prom_yml)

        alerts_yml = (
            REPO_ROOT / "infrastructure" / "monitoring" / "prometheus" / "alert_rules.yml"
        ).read_text(encoding="utf-8")
        metrics_py = (BACKEND_ROOT / "app" / "core" / "metrics.py").read_text(encoding="utf-8")
        defined_metrics = set(re.findall(r'"(reconcileiq_[a-z0-9_]+)"', metrics_py))
        expr_lines: list[str] = []
        in_expr_block = False
        for line in alerts_yml.splitlines():
            stripped = line.strip()
            if stripped.startswith("expr:"):
                expr_body = stripped[len("expr:") :].strip()
                in_expr_block = expr_body in {"|", ">"}
                if not in_expr_block:
                    expr_lines.append(expr_body)
            elif in_expr_block:
                if line.startswith((" " * 10, "\t")):
                    expr_lines.append(stripped)
                else:
                    in_expr_block = False

        referenced_in_alerts = set(re.findall(r"\b(reconcileiq_[a-z0-9_]+)\b", "\n".join(expr_lines)))
        self.assertTrue(referenced_in_alerts, "Expected alert rules to reference reconcileiq metrics")
        for metric_name in referenced_in_alerts:
            base_name = re.sub(r"_(bucket|sum|count)$", "", metric_name)
            self.assertIn(
                base_name,
                defined_metrics,
                f"Alert rule references undefined metric: {metric_name}",
            )

    def test_grafana_dashboard_json_valid_and_grounded_in_real_metrics(self) -> None:
        ds_yml = (
            REPO_ROOT
            / "infrastructure"
            / "monitoring"
            / "grafana"
            / "provisioning"
            / "datasources"
            / "prometheus.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("uid: reconcileiq-prometheus", ds_yml)
        self.assertIn("url: http://prometheus:9090", ds_yml)

        dash_yml = (
            REPO_ROOT
            / "infrastructure"
            / "monitoring"
            / "grafana"
            / "provisioning"
            / "dashboards"
            / "dashboards.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("/var/lib/grafana/dashboards", dash_yml)

        dashboard_path = (
            REPO_ROOT
            / "infrastructure"
            / "monitoring"
            / "grafana"
            / "dashboards"
            / "reconcileiq-overview.json"
        )
        dashboard = json.loads(dashboard_path.read_text(encoding="utf-8"))
        self.assertEqual(dashboard["uid"], "reconcileiq-overview")
        self.assertGreaterEqual(len(dashboard["panels"]), 8)

        metrics_py = (BACKEND_ROOT / "app" / "core" / "metrics.py").read_text(encoding="utf-8")
        defined_metrics = set(re.findall(r'"(reconcileiq_[a-z0-9_]+)"', metrics_py))

        for panel in dashboard["panels"]:
            self.assertEqual(panel["datasource"]["uid"], "reconcileiq-prometheus")
            for target in panel.get("targets", []):
                expr = target.get("expr", "")
                for metric_name in re.findall(r"\b(reconcileiq_[a-z0-9_]+)\b", expr):
                    base_name = re.sub(r"_(bucket|sum|count)$", "", metric_name)
                    self.assertIn(
                        base_name,
                        defined_metrics,
                        f"Panel '{panel.get('title')}' references undefined metric: {metric_name}",
                    )
                # Ensure no unbacked exporter metrics are invented
                self.assertNotIn("pg_stat_", expr)
                self.assertNotIn("redis_connected_clients", expr)

    def test_compose_and_env_example_security_hygiene(self) -> None:
        compose = (REPO_ROOT / "infrastructure" / "docker-compose.yml").read_text(encoding="utf-8")
        self.assertIn('profiles: ["monitoring"]', compose)
        self.assertIn("127.0.0.1:9090:9090", compose)
        self.assertIn("127.0.0.1:3001:3000", compose)
        self.assertIn("PROMETHEUS_MULTIPROC_DIR", compose)
        self.assertIn('ENABLE_WORKER_METRICS_SERVER: "true"', compose)
        self.assertIn('GF_AUTH_ANONYMOUS_ENABLED: "false"', compose)
        self.assertIn('GF_USERS_ALLOW_SIGN_UP: "false"', compose)
        # Compose must never fail normal startup when GRAFANA_ADMIN_* is unset
        self.assertNotIn("GRAFANA_ADMIN_PASSWORD:?", compose)
        self.assertNotIn("GRAFANA_ADMIN_USER:?", compose)
        # Never hardcode passwords in tracked compose/env files
        self.assertNotIn('GF_SECURITY_ADMIN_PASSWORD: "admin"', compose)

        env_example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
        self.assertIn('METRICS_ENABLED="true"', env_example)
        self.assertIn('GRAFANA_ADMIN_USER=""', env_example)
        self.assertIn('GRAFANA_ADMIN_PASSWORD=""', env_example)

    def test_label_normalizers_and_safe_noop_without_prometheus_client(self) -> None:
        self.assertEqual(normalize_http_method("get"), "GET")
        self.assertEqual(normalize_http_method("PURGE"), "OTHER")
        self.assertEqual(normalize_route_template("/api/v1/imports/{statement_id}"), "/api/v1/imports/{statement_id}")
        self.assertEqual(normalize_route_template("relative/unsafe"), "unmatched")
        self.assertEqual(normalize_route_template("middleware_rejected"), "middleware_rejected")
        self.assertEqual(normalize_celery_task_name("reconcileiq.run_reconciliation"), "reconcileiq.run_reconciliation")
        self.assertEqual(normalize_celery_task_name("arbitrary.task.123"), "other")

        with patch.dict(os.environ, {"METRICS_ENABLED": "false"}):
            # Must safely act as no-ops and never raise
            record_http_request(method="GET", route="/api/v1/health", status_code=200, duration_seconds=0.01)
            record_reconciliation_run(stage_group="deterministic", status="completed", duration_seconds=0.5)
            record_matching_decision(match_stage="stage_1_exact", outcome="auto_matched")
            record_import_result(
                source_type="bank_statement",
                outcome="failed",
                duration_seconds=0.1,
                error_category="csv_validation",
            )
            record_celery_task_started("reconcileiq.run_reconciliation")
            record_celery_task_finished(
                task_name="reconcileiq.run_reconciliation",
                outcome="succeeded",
                duration_seconds=0.2,
            )
            record_readiness_probe("database", healthy=True, latency_ms=1.2)
            mark_multiprocess_worker_dead()
            payload, content_type = render_prometheus_metrics()
            self.assertIsInstance(payload, bytes)
            self.assertIn("text/plain", content_type)


@unittest.skipUnless(
    FULL_BACKEND_AVAILABLE and PROMETHEUS_CLIENT_AVAILABLE,
    "Full FastAPI/prometheus_client runtime dependencies are not installed in this environment.",
)
class Phase73RuntimeMetricsTests(unittest.TestCase):
    def setUp(self) -> None:
        get_settings.cache_clear()

    def tearDown(self) -> None:
        get_settings.cache_clear()

    def test_metrics_endpoint_exposition_disabled_flag_and_duplicate_create_app(self) -> None:
        with patch.dict(os.environ, {"METRICS_ENABLED": "true"}, clear=False):
            get_settings.cache_clear()
            app1 = create_app()
            # Calling create_app() multiple times must not raise duplicate timeseries errors
            app2 = create_app()
            client = TestClient(app2, base_url="http://testserver")

            live_resp = client.get("/api/v1/health/live")
            self.assertEqual(live_resp.status_code, 200)

            not_found_resp = client.get("/api/v1/does-not-exist/9f4b2c1a")
            self.assertEqual(not_found_resp.status_code, 404)

            oversize_resp = client.post(
                "/api/v1/auth/login",
                headers={"Content-Length": str(50 * 1024 * 1024)},
                json={"email": "a@example.com", "password": "pw"},
            )
            self.assertEqual(oversize_resp.status_code, 413)

            with (
                patch(
                    "app.api.v1.router.probe_database",
                    return_value=DatabaseProbeResult(True, True, 1.5, "ok"),
                ),
                patch(
                    "app.api.v1.router.probe_redis",
                    return_value=RedisProbeResult(True, True, 0.9, "ok"),
                ),
            ):
                ready_resp = client.get("/api/v1/health/ready")
            self.assertEqual(ready_resp.status_code, 200)

            record_reconciliation_run(
                stage_group="deterministic",
                status="completed",
                duration_seconds=0.42,
            )
            record_matching_decision(match_stage="stage_1_exact", outcome="auto_matched")
            record_import_result(
                source_type="bank_statement",
                outcome="failed",
                duration_seconds=0.15,
                error_category="csv_validation",
            )

            metrics_resp = client.get("/metrics")
            self.assertEqual(metrics_resp.status_code, 200)
            self.assertEqual(metrics_resp.headers.get("Cache-Control"), "no-store")
            body = metrics_resp.text

            self.assertIn("reconcileiq_http_requests_total", body)
            self.assertIn('route="/api/v1/health/live"', body)
            self.assertIn('route="unmatched"', body)
            self.assertIn('route="middleware_rejected"', body)
            self.assertNotIn("9f4b2c1a", body)
            self.assertIn("reconcileiq_http_request_duration_seconds_bucket", body)
            self.assertIn('reconcileiq_http_requests_in_progress{method="GET"} 0.0', body)
            self.assertIn('reconcileiq_readiness_probes_total{component="database",outcome="healthy"}', body)
            self.assertIn('reconcileiq_readiness_probes_total{component="redis",outcome="healthy"}', body)
            self.assertIn('reconcileiq_reconciliation_runs_total{stage_group="deterministic",status="completed"}', body)
            self.assertIn('reconcileiq_matching_decisions_total{match_stage="stage_1_exact",outcome="auto_matched"}', body)
            self.assertIn('reconcileiq_import_failures_total{error_category="csv_validation",source_type="bank_statement"}', body)
            # Scrape endpoint must not record self-referential HTTP traffic metrics
            self.assertNotIn('route="/metrics"', body)
            self.assertIsNotNone(app1)

        with patch.dict(os.environ, {"METRICS_ENABLED": "false"}, clear=False):
            get_settings.cache_clear()
            disabled_app = create_app()
            disabled_client = TestClient(disabled_app, base_url="http://testserver")
            disabled_resp = disabled_client.get("/metrics")
            self.assertEqual(disabled_resp.status_code, 404)

    def test_celery_lifecycle_signals_record_succeeded_retried_failed_and_duplicate_skip(self) -> None:
        with patch.dict(os.environ, {"METRICS_ENABLED": "true"}, clear=False):
            get_settings.cache_clear()

            task_success = SimpleNamespace(
                name="reconcileiq.run_reconciliation",
                request=SimpleNamespace(id="task-ok-1", headers={}),
            )
            _bind_worker_correlation_context(task_id="task-ok-1", task=task_success)
            _record_task_success_metrics(sender=task_success)
            _complete_task_metrics(task_id="task-ok-1", task_name=task_success.name, outcome="failed")

            task_dup = SimpleNamespace(
                name="reconcileiq.run_reconciliation",
                request=SimpleNamespace(id="task-dup-2", headers={}),
            )
            _bind_worker_correlation_context(task_id="task-dup-2", task=task_dup)
            mark_celery_task_duplicate_skipped("task-dup-2")
            _record_task_success_metrics(sender=task_dup)

            task_retry = SimpleNamespace(
                name="reconcileiq.run_ai_assisted_matching",
                request=SimpleNamespace(id="task-retry-3", headers={}),
            )
            _bind_worker_correlation_context(task_id="task-retry-3", task=task_retry)
            _record_task_retry_metrics(sender=task_retry, request=task_retry.request)

            task_fail = SimpleNamespace(
                name="reconcileiq.run_ai_assisted_matching",
                request=SimpleNamespace(id="task-fail-4", headers={}),
            )
            _bind_worker_correlation_context(task_id="task-fail-4", task=task_fail)
            _record_task_failure_metrics(sender=task_fail, task_id="task-fail-4")

            payload, _ = render_prometheus_metrics()
            text = payload.decode("utf-8")
            self.assertIn(
                'reconcileiq_celery_tasks_total{outcome="succeeded",task_name="reconcileiq.run_reconciliation"}',
                text,
            )
            self.assertIn(
                'reconcileiq_celery_tasks_total{outcome="duplicate_skipped",task_name="reconcileiq.run_reconciliation"}',
                text,
            )
            self.assertIn(
                'reconcileiq_celery_tasks_total{outcome="retried",task_name="reconcileiq.run_ai_assisted_matching"}',
                text,
            )
            self.assertIn(
                'reconcileiq_celery_tasks_total{outcome="failed",task_name="reconcileiq.run_ai_assisted_matching"}',
                text,
            )
            self.assertIn('reconcileiq_celery_tasks_in_progress{task_name="reconcileiq.run_reconciliation"} 0.0', text)
            self.assertIn('reconcileiq_celery_tasks_in_progress{task_name="reconcileiq.run_ai_assisted_matching"} 0.0', text)


if __name__ == "__main__":
    unittest.main()
