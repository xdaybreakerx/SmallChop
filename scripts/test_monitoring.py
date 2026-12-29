"""Offline validation of the opt-in local Prometheus and Grafana profile."""
import json
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parent.parent
COMPOSE_LOCAL = ROOT / "deploy/compose.local.yml"
COMPOSE_PROD = ROOT / "deploy/docker-compose.yml"
PROMETHEUS_CFG = ROOT / "deploy/monitoring/prometheus.yml"
DATASOURCE_CFG = ROOT / "deploy/monitoring/grafana/provisioning/datasources/prometheus.yml"
DASHBOARD_PROVIDER = ROOT / "deploy/monitoring/grafana/provisioning/dashboards/dashboards.yml"
DASHBOARD_JSON = ROOT / "deploy/monitoring/grafana/dashboards/smallchop-overview.json"


def service_blocks(text):
    """Split top-level Compose services into {name: indented_body} using stdlib only."""
    lines = text.splitlines()
    in_services = False
    current = None
    blocks = {}
    for line in lines:
        if not in_services:
            if line == "services:":
                in_services = True
            continue
        if line and not line.startswith((" ", "#")):
            break
        match = re.match(r"^  ([a-zA-Z0-9_-]+):\s*$", line)
        if match:
            current = match.group(1)
            blocks[current] = []
        elif current is not None:
            blocks[current].append(line)
    return {name: "\n".join(body) for name, body in blocks.items()}


def normalize_promql(expr):
    return " ".join(expr.split())


class MonitoringProfileTests(unittest.TestCase):
    def test_compose_local_monitoring_services_are_opt_in_and_hardened(self):
        content = COMPOSE_LOCAL.read_text()
        services = service_blocks(content)
        self.assertEqual(set(services), {"caddy", "app", "redis", "mongo", "prometheus", "grafana"})

        for default_service in ("caddy", "app", "redis", "mongo"):
            with self.subTest(default_service=default_service):
                self.assertNotIn("profiles:", services[default_service])

        # Prometheus version matches the pinned promtool version in CI.
        ci = (ROOT / ".github/workflows/go-ci.yml").read_text()
        ci_prom_version = re.search(r"version=([0-9]+\.[0-9]+\.[0-9]+)", ci).group(1)

        prom = services["prometheus"]
        self.assertIn(f"image: prom/prometheus:v{ci_prom_version}", prom)
        self.assertIn("profiles: [monitoring]", prom)
        self.assertIn("--config.file=/etc/prometheus/prometheus.yml", prom)
        self.assertIn("--storage.tsdb.path=/prometheus", prom)
        self.assertIn("--storage.tsdb.retention.time=24h", prom)
        self.assertIn("--storage.tsdb.retention.size=256MB", prom)
        self.assertIn("./deploy/monitoring/prometheus.yml:/etc/prometheus/prometheus.yml:ro", prom)
        self.assertIn("prometheus-data:/prometheus", prom)
        self.assertNotIn("ports:", prom)
        self.assertNotIn("env_file:", prom)
        self.assertNotIn("9090:9090", content)
        self.assertIn("http://127.0.0.1:9090/-/ready", prom)

        grafana = services["grafana"]
        self.assertRegex(grafana, r"image: grafana/grafana-oss:[0-9]+\.[0-9]+\.[0-9]+")
        self.assertIn("profiles: [monitoring]", grafana)
        self.assertIn('"127.0.0.1:${LOCAL_GRAFANA_PORT:-3000}:3000"', grafana)
        published = re.findall(r'^\s*-\s*"([^"]+:\d+)"\s*$', grafana, re.MULTILINE)
        self.assertEqual(published, ["127.0.0.1:${LOCAL_GRAFANA_PORT:-3000}:3000"])
        self.assertIn('GF_AUTH_ANONYMOUS_ENABLED: "true"', grafana)
        self.assertIn("GF_AUTH_ANONYMOUS_ORG_ROLE: Viewer", grafana)
        self.assertIn('GF_AUTH_DISABLE_LOGIN_FORM: "true"', grafana)
        self.assertIn('GF_USERS_ALLOW_SIGN_UP: "false"', grafana)
        self.assertIn("./deploy/monitoring/grafana/provisioning:/etc/grafana/provisioning:ro", grafana)
        self.assertIn("./deploy/monitoring/grafana/dashboards:/var/lib/grafana/dashboards:ro", grafana)
        self.assertIn("GF_DASHBOARDS_DEFAULT_HOME_DASHBOARD_PATH: /var/lib/grafana/dashboards/smallchop-overview.json", grafana)
        self.assertNotIn("env_file:", grafana)
        self.assertIn("http://127.0.0.1:3000/api/health", grafana)

        self.assertIn("\n  prometheus-data:", content)

    def test_production_compose_remains_unaffected(self):
        services = service_blocks(COMPOSE_PROD.read_text())
        self.assertEqual(set(services), {"caddy", "app", "redis", "mongo"})

    def test_prometheus_config_targets_internal_app_metrics(self):
        text = PROMETHEUS_CFG.read_text()
        self.assertIn("scrape_interval: 15s", text)
        self.assertIn("job_name: smallchop", text)
        self.assertIn("metrics_path: /metrics", text)
        self.assertIn("- app:9090", text)

    def test_grafana_provisioning_files_match_compose_and_datasource_uid(self):
        ds = DATASOURCE_CFG.read_text()
        for expected in (
            "apiVersion: 1",
            "uid: smallchop-prometheus",
            "type: prometheus",
            "access: proxy",
            "url: http://prometheus:9090",
            "isDefault: true",
            "editable: false",
        ):
            self.assertIn(expected, ds)

        provider = DASHBOARD_PROVIDER.read_text()
        for expected in (
            "apiVersion: 1",
            "type: file",
            "disableDeletion: true",
            "editable: false",
            "path: /var/lib/grafana/dashboards",
        ):
            self.assertIn(expected, provider)

    def test_dashboard_structure_and_queries_match_operations_and_metrics(self):
        dashboard = json.loads(DASHBOARD_JSON.read_text())
        self.assertEqual(dashboard["uid"], "smallchop-overview")
        self.assertFalse(dashboard["editable"])
        panels = dashboard["panels"]
        self.assertGreaterEqual(len(panels), 6)

        ids = [panel["id"] for panel in panels]
        self.assertEqual(len(ids), len(set(ids)), "panel IDs must be unique")

        occupied = set()
        expressions = []
        for panel in panels:
            self.assertEqual(panel["datasource"], {"type": "prometheus", "uid": "smallchop-prometheus"})
            pos = panel["gridPos"]
            self.assertGreater(pos["w"], 0)
            self.assertGreater(pos["h"], 0)
            self.assertGreaterEqual(pos["x"], 0)
            self.assertLessEqual(pos["x"] + pos["w"], 24)
            for col in range(pos["x"], pos["x"] + pos["w"]):
                for row in range(pos["y"], pos["y"] + pos["h"]):
                    self.assertNotIn((col, row), occupied, f"overlapping panel {panel['id']} at ({col}, {row})")
                    occupied.add((col, row))
            targets = panel.get("targets", [])
            self.assertTrue(targets, f"panel {panel['id']} has no targets")
            for target in targets:
                self.assertEqual(target["datasource"], {"type": "prometheus", "uid": "smallchop-prometheus"})
                expressions.append(normalize_promql(target["expr"]))

        # Exact error-ratio query from scripts/testdata/error-ratio.rules.yml (and OPERATIONS.md).
        rules = (ROOT / "scripts/testdata/error-ratio.rules.yml").read_text()
        error_ratio_expr = normalize_promql(rules.split("expr: |-\n", 1)[1])
        self.assertIn(error_ratio_expr, expressions)

        expected_queries = [
            'up{job="smallchop"}',
            'sum(rate(smallchop_cache_reads_total{outcome="hit"}[5m])) / sum(rate(smallchop_cache_reads_total[5m]))',
            'histogram_quantile(0.95, sum by (le) (rate(smallchop_http_request_duration_seconds_bucket{route="/r/{code}"}[5m])))',
            'histogram_quantile(0.99, sum by (le) (rate(smallchop_http_request_duration_seconds_bucket{route="/r/{code}"}[5m])))',
            'sum by (route) (rate(smallchop_rate_limited_requests_total[5m]))',
            'sum by (dependency, operation) (rate(smallchop_dependency_failures_total[5m]))',
        ]
        for query in expected_queries:
            with self.subTest(query=query):
                self.assertIn(query, expressions)

        # Every referenced smallchop_* metric must exist in internal/observability/observability.go.
        obs_src = (ROOT / "internal/observability/observability.go").read_text()
        exported = set(re.findall(r'Name:\s*"(smallchop_[a-z0-9_]+)"', obs_src))
        for expr in expressions:
            for metric in re.findall(r"smallchop_[a-z0-9_]+", expr):
                base = re.sub(r"_(bucket|sum|count)$", "", metric)
                self.assertIn(base, exported, f"unknown metric {metric} in {expr}")

    def test_local_env_example_and_docs_document_monitoring_profile(self):
        env_example = (ROOT / "deploy/env/local.env.example").read_text()
        self.assertIn("LOCAL_GRAFANA_PORT=3000", env_example)
        for doc in ("OPERATIONS.md", "CONTRIBUTING.md"):
            with self.subTest(doc=doc):
                text = (ROOT / doc).read_text()
                self.assertIn("COMPOSE_PROFILES=monitoring", text)
                self.assertIn("LOCAL_GRAFANA_PORT", text)


if __name__ == "__main__":
    unittest.main()
