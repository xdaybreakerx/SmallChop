"""Containment and failure-evidence checks without starting Docker."""
import contextlib
import fcntl
import io
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location("check_dependencies", Path(__file__).with_name("check-dependencies.py"))
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


class DependencyCheckTests(unittest.TestCase):
    def test_existing_resources_are_never_reused_or_cleaned(self):
        for resource in ["ps", "volume", "network"]:
            with self.subTest(resource=resource):
                calls = []

                def run(args, **kwargs):
                    calls.append(args)
                    return "existing-resource" if args[1] == resource else ""

                with patch.object(check, "run", side_effect=run):
                    with self.assertRaises(RuntimeError):
                        check.check_dependencies()
                self.assertFalse(any(args[1] == "compose" for args in calls))

    def test_failed_setup_retains_evidence_and_cleanup_outcome(self):
        for cleanup_fails in [False, True]:
            with self.subTest(cleanup_fails=cleanup_fails):
                calls = []

                def run(args, **kwargs):
                    calls.append(args)
                    if args[1] != "compose":
                        return ""
                    if "up" in args:
                        raise RuntimeError("synthetic setup failure")
                    if "down" in args and cleanup_fails:
                        raise RuntimeError("synthetic cleanup failure")
                    return ""

                output = io.StringIO()
                with patch.object(check, "run", side_effect=run), contextlib.redirect_stdout(output):
                    with self.assertRaises(RuntimeError):
                        check.check_dependencies()
                result = json.loads(output.getvalue())
                self.assertEqual(result["result"], "FAIL")
                self.assertEqual(result["error"], "synthetic setup failure")
                self.assertEqual(result["cleanup"], "failed" if cleanup_fails else "completed")
                self.assertEqual([(p["phase"], p["result"]) for p in result["phases"]], [("baseline", "FAIL")])
                self.assertIn("unavailable", result["diagnostics"]["app_process"])
                self.assertTrue(any("down" in args and "--volumes" in args for args in calls))

    def test_failure_keeps_redacted_stderr_and_allowlisted_app_log_before_cleanup(self):
        noise = "".join(f"pull progress {number} {'.' * 200}\n" for number in range(100))
        stderr = (noise + "\x1b[31mauth local_redis_password at mongodb://user:hunter2@mongo/db\x1b[0m\n"
                  "GET https://example.com/path?token=abc#part failed\n")
        app_log = "\n".join([
            "panic: raw text is dropped",
            json.dumps({"level": "ERROR", "msg": "required MongoDB startup failed", "reason": "dns",
                        "error": "mongodb://user:hunter2@mongo"}),
            json.dumps({"level": "INFO", "msg": "Error writing rate limit response: write tcp 10.0.0.9"}),
        ])
        calls = []

        def run(args, **kwargs):
            calls.append(args)
            if "up" in args:
                raise subprocess.CalledProcessError(1, args, stderr=stderr)
            if "down" in args:
                raise subprocess.TimeoutExpired(args, 180, stderr=b"down stalled: local_app_password")
            return app_log if "logs" in args else ""

        output = io.StringIO()
        with patch.object(check, "run", side_effect=run), contextlib.redirect_stdout(output):
            with self.assertRaises(subprocess.TimeoutExpired):
                check.check_dependencies()
        result = json.loads(output.getvalue())
        tail = "\n".join(result["stderr_tail"])
        self.assertLessEqual(len(tail), 2000)
        self.assertLessEqual(len(result["stderr_tail"]), 20)
        self.assertIn("auth [redacted] at mongodb://[redacted]@mongo/db", tail)
        self.assertIn("GET https://example.com/path?[redacted] failed", tail)
        self.assertEqual(result["cleanup_stderr_tail"], ["down stalled: [redacted]"])
        self.assertEqual(result["diagnostics"]["app_log"], [
            {"level": "ERROR", "msg": "required MongoDB startup failed", "reason": "dns"},
            {"level": "INFO", "msg": "Error writing rate limit response"},
        ])
        for private in ["hunter2", "token=abc", "local_redis_password", "local_app_password", "10.0.0.9"]:
            self.assertNotIn(private, output.getvalue())
        self.assertLess(next(i for i, args in enumerate(calls) if "logs" in args),
                        next(i for i, args in enumerate(calls) if "down" in args))

    def test_evidence_survives_a_later_phase_failure_and_separates_lifetimes(self):
        evidence = check.Evidence()
        with evidence.phase("baseline", 1):
            evidence.current["requests"].append("first-process")
        with self.assertRaisesRegex(AssertionError, "synthetic"):
            with evidence.phase("restart", 2):
                evidence.current["requests"].append("second-process")
                raise AssertionError("synthetic")
        self.assertEqual([phase["result"] for phase in evidence.phases], ["PASS", "FAIL"])
        self.assertEqual(evidence.phases[1]["error"], "synthetic")
        self.assertEqual(evidence.requests(1), ["first-process"])
        self.assertEqual(evidence.requests(2), ["second-process"])

    def test_request_log_expectations_follow_the_logging_policy(self):
        kept, dropped = "0" * 15 + "0" + "f" * 16, "0" * 15 + "1" + "0" * 16
        self.assertTrue(check.sampled(kept))
        self.assertTrue(check.sampled("0000000000000064" + "0" * 16))  # 100
        self.assertFalse(check.sampled(dropped))

        def observation(path, status, request_id, failed=()):
            return {"path": path, "status": status, "request_id": request_id, "failed_operations": list(failed)}

        for expected, request in [
            ("ERROR", observation("/shorten", 503, dropped, ["mongo save"])),
            ("WARN", observation("/r/c", 308, dropped, ["redis get", "redis set"])),
            (None, observation("/r/c", 308, dropped)),
            (None, observation("/r/999999", 404, dropped)),
            (None, observation("/livez", 200, kept)),
            (None, observation("/readyz", 200, kept)),
            ("INFO", observation("/r/c", 308, kept)),
            ("WARN", observation("/r/c", 429, kept)),
            (None, observation("/r/c", 429, dropped)),
        ]:
            with self.subTest(request=request):
                self.assertEqual(check.expected_level(request), expected)

    def test_request_logs_reject_missing_extra_and_split_events(self):
        dropped = "0" * 15 + "1" + "0" * 16
        fallback = {"path": "/r/c", "status": 308, "request_id": dropped,
                    "failed_operations": ["redis get", "redis set"]}
        clean = {"path": "/r/c", "status": 308, "request_id": "a" * 15 + "1" + "0" * 16, "failed_operations": []}
        self.assertFalse(check.sampled(clean["request_id"]))
        event = {"msg": "http request completed", "level": "WARN", "request_id": dropped, "status": 308,
                 "route": "/r/{code}", "handler_duration_seconds": 0.001,
                 "dependency_failures": ["redis get", "redis set"]}
        lifecycle = {"msg": "HTTP listeners starting", "level": "INFO"}
        self.assertEqual(check.check_request_logs([fallback, clean], [lifecycle, event]), 1)
        for logs in [
            [],
            [event, event],
            [{**event, "level": "INFO"}],
            [{**event, "dependency_failures": ["redis get"]}],
            [event, {**event, "request_id": clean["request_id"]}],
            [event, {"msg": "dependency operation failed", "request_id": dropped}],
        ]:
            with self.subTest(logs=logs), self.assertRaises(AssertionError):
                check.check_request_logs([fallback, clean], logs)

    def test_overlapping_local_check_is_refused_before_docker(self):
        project = "smallchop-local-lock-unit-test"
        path = Path(tempfile.gettempdir()) / (project + ".lock")
        with path.open("a") as owned_lock:
            fcntl.flock(owned_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with patch.object(check, "PROJECT", project), patch.object(check, "check_dependencies") as operation:
                with self.assertRaisesRegex(RuntimeError, "Another local"):
                    check.main()
                operation.assert_not_called()


if __name__ == "__main__":
    unittest.main()
