"""Routing-check safeguards and assertions without starting Docker."""
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("check_routing", Path(__file__).with_name("check-production-routing.py"))
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


def caddy_only():
    return {"services": {"caddy": {"ports": [{"target": 443}, {"target": 80}]}, "app": {}}}


class RoutingCheckTests(unittest.TestCase):
    def test_existing_resources_are_never_reused_or_cleaned(self):
        for resource in ["ps", "volume", "network"]:
            with self.subTest(resource=resource):
                calls = []

                def run(args, **kwargs):
                    calls.append(args)
                    return "existing-resource" if args[1] == resource else ""

                with patch.object(check, "run", side_effect=run):
                    with self.assertRaises(RuntimeError):
                        check.check_routing()
                self.assertFalse(any(args[1] == "compose" for args in calls))

    def test_failed_setup_retains_evidence_and_cleans_up(self):
        calls = []

        def run(args, **kwargs):
            calls.append(args)
            if "config" in args:
                return json.dumps(caddy_only())
            if "up" in args:
                raise RuntimeError("synthetic setup failure")
            return ""

        output = io.StringIO()
        with patch.object(check, "run", side_effect=run), contextlib.redirect_stdout(output):
            with self.assertRaises(RuntimeError):
                check.check_routing()
        result = json.loads(output.getvalue())
        self.assertEqual((result["result"], result["cleanup"]), ("FAIL", "completed"))
        self.assertEqual(result["error"], "synthetic setup failure")
        self.assertEqual(len(result["checks"]), 1)
        self.assertTrue(any("down" in args and "--volumes" in args for args in calls))

    def test_failure_keeps_redacted_stderr_and_logs_before_cleanup(self):
        calls = []

        def run(args, **kwargs):
            calls.append(args)
            if "config" in args:
                return json.dumps(caddy_only())
            if "up" in args:
                raise subprocess.CalledProcessError(1, args, stderr="unhealthy: local_redis_password")
            if "logs" in args and "caddy" in args:
                return "caddy-1 | dial https://user:hunter2@app:8080 local_app_password"
            if "logs" in args:
                return json.dumps({"msg": "server exited", "error": "hunter2"})
            return ""

        output = io.StringIO()
        with patch.object(check, "run", side_effect=run), contextlib.redirect_stdout(output):
            with self.assertRaises(subprocess.CalledProcessError):
                check.check_routing()
        result = json.loads(output.getvalue())
        self.assertEqual(result["stderr_tail"], ["unhealthy: [redacted]"])
        self.assertEqual(result["diagnostics"], {
            "app_log": [{"msg": "server exited"}],
            "caddy_log": ["caddy-1 | dial https://[redacted]@app:8080 [redacted]"],
        })
        self.assertNotIn("hunter2", output.getvalue())
        self.assertIn("down", calls[-1])

    def test_published_app_ports_and_host_networking_are_rejected(self):
        check.check_publication(caddy_only())
        for change in [{"ports": [{"target": 9090}]}, {"ports": [{"target": 8080}]}, {"network_mode": "host"}]:
            with self.subTest(change=change):
                config = caddy_only()
                config["services"]["app"] = change
                with self.assertRaises(AssertionError):
                    check.check_publication(config)

    def test_settings_use_a_local_host_and_internal_certificates(self):
        values = check.settings()
        self.assertTrue(values["DOMAIN_NAME"].endswith(".test"))
        self.assertEqual(values["EMAIL"], "internal")
        self.assertEqual(values["METRICS_LISTEN_ADDR"], "")
        self.assertEqual(values["APP_IMAGE"], f"{check.PROJECT}/app:local-test")
        caddyfile = (check.ROOT / "deploy/caddy/Caddyfile").read_text()
        self.assertIn("{$DOMAIN_NAME}", caddyfile)
        self.assertIn("tls {$EMAIL}", caddyfile)

    def test_compose_binds_unpublished_internal_metrics_listener(self):
        for rel in ("deploy/docker-compose.yml", "deploy/compose.local.yml"):
            with self.subTest(file=rel):
                content = (check.ROOT / rel).read_text()
                self.assertIn("METRICS_LISTEN_ADDR: ${METRICS_LISTEN_ADDR:-:9090}", content)
                self.assertNotIn("9090:9090", content)

    def test_traffic_counts_only_application_request_counters(self):
        metrics = ('# TYPE smallchop_http_requests_total counter\n'
                   'smallchop_http_requests_total{method="GET",route="/r/{code}",status_class="3xx"} 2\n'
                   'smallchop_cache_reads_total{outcome="hit"} 1\n')
        self.assertEqual(check.app_traffic(metrics), {'method="GET",route="/r/{code}",status_class="3xx"': 2.0})


if __name__ == "__main__":
    unittest.main()
