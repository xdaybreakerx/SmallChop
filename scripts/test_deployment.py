"""Offline validation of production deployment env replacement, Compose reliability, and CD contract."""
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
WRITE_ENV_SCRIPT = ROOT / "scripts/write-production-env.sh"
COMPOSE_PROD = ROOT / "deploy/docker-compose.yml"
CD_WORKFLOW = ROOT / ".github/workflows/go-cd.yml"
CI_WORKFLOW = ROOT / ".github/workflows/go-ci.yml"
PROD_ENV_EXAMPLE = ROOT / "deploy/env/production.env.example"
GHA_ENV_EXAMPLE = ROOT / "deploy/env/github-actions.env.example"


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


class WriteProductionEnvTests(unittest.TestCase):
    def _run_writer(self, target, content):
        return subprocess.run(
            ["sh", str(WRITE_ENV_SCRIPT), str(target)],
            input=content,
            text=True,
            capture_output=True,
        )

    def test_replaces_existing_env_removes_stale_keys_and_sets_mode_600(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            first = (
                "PUBLIC_BASE_URL=https://synth-v1.example\n"
                "STALE_KEY=remove-me\n"
                "DOLLAR_VALUE=abc$def\"quoted\"\n"
                "REDIS_PASSWORD=synth_redis_v1\n"
            )
            res1 = self._run_writer(env_path, first)
            self.assertEqual(res1.returncode, 0, res1.stderr)
            self.assertEqual(env_path.read_text(), first)
            self.assertEqual(stat.S_IMODE(env_path.stat().st_mode), 0o600)

            second = (
                "PUBLIC_BASE_URL=https://synth-v2.example\n"
                "REDIS_PASSWORD=synth_redis_v2\n"
                "NEW_KEY=a=b=c\n"
            )
            res2 = self._run_writer(env_path, second)
            self.assertEqual(res2.returncode, 0, res2.stderr)
            actual = env_path.read_text()
            self.assertEqual(actual, second)
            self.assertNotIn("STALE_KEY", actual)
            self.assertNotIn("synth_redis_v1", actual)
            self.assertEqual(stat.S_IMODE(env_path.stat().st_mode), 0o600)

            keys = [line.split("=", 1)[0] for line in actual.splitlines() if "=" in line]
            self.assertEqual(len(keys), len(set(keys)), f"duplicate keys found: {keys}")

    def test_preserves_existing_env_when_validation_fails(self):
        sentinel = "PUBLIC_BASE_URL=https://keep.example\nKEEP_KEY=synth_keep\n"
        cases = {
            "empty": "",
            "whitespace_only": "   \n\t\n",
            "missing_public_base_url": "REDIS_PASSWORD=synth_secret_value\n",
            "commented_public_base_url": "# PUBLIC_BASE_URL=https://commented.example\nREDIS_PASSWORD=synth_secret_value\n",
            "empty_public_base_url": "PUBLIC_BASE_URL=\nREDIS_PASSWORD=synth_secret_value\n",
            "quoted_empty_public_base_url": 'PUBLIC_BASE_URL=""\nREDIS_PASSWORD=synth_secret_value\n',
            "non_http_scheme": "PUBLIC_BASE_URL=ftp://synth.example\nREDIS_PASSWORD=synth_secret_value\n",
            "missing_host": "PUBLIC_BASE_URL=https://\nREDIS_PASSWORD=synth_secret_value\n",
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            env_path.write_text(sentinel)
            env_path.chmod(0o600)
            for name, payload in cases.items():
                with self.subTest(case=name):
                    result = self._run_writer(env_path, payload)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(env_path.read_text(), sentinel)
                    self.assertNotIn("synth_secret_value", result.stdout + result.stderr)

    def test_accepts_quoted_and_crlf_public_base_url(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            for payload in (
                'PUBLIC_BASE_URL="https://synth.example"\n',
                "PUBLIC_BASE_URL='http://127.0.0.1:8080'\r\n",
            ):
                with self.subTest(payload=payload):
                    result = subprocess.run(
                        ["sh", str(WRITE_ENV_SCRIPT), str(env_path)],
                        input=payload.encode(),
                        capture_output=True,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr.decode())
                    self.assertEqual(env_path.read_bytes().decode(), payload)


class ProductionComposeAndCDTests(unittest.TestCase):
    def test_production_compose_uses_immutable_image_and_requires_public_base_url(self):
        services = service_blocks(COMPOSE_PROD.read_text())
        self.assertEqual(set(services), {"caddy", "app", "redis", "mongo"})

        app = services["app"]
        self.assertIn("image: ${APP_IMAGE:?", app)
        self.assertNotIn("build:", app)
        self.assertIn("PUBLIC_BASE_URL: ${PUBLIC_BASE_URL:?", app)
        self.assertIn("METRICS_LISTEN_ADDR: ${METRICS_LISTEN_ADDR:-:9090}", app)
        self.assertIn("TRUSTED_PROXY_IPS: ${PROXY_IP:-172.30.81.2}", app)
        self.assertNotIn("ports:", app)

    def test_production_compose_has_restart_policies_and_health_gating(self):
        services = service_blocks(COMPOSE_PROD.read_text())
        for name, body in services.items():
            with self.subTest(service=name):
                self.assertIn("restart: unless-stopped", body)

        app = services["app"]
        self.assertIn("http://127.0.0.1:8080/livez", app)
        self.assertRegex(app, r"mongo:\s+condition: service_healthy")
        self.assertRegex(app, r"redis:\s+condition: service_started")
        self.assertNotRegex(app, r"redis:\s+condition: service_healthy")

        caddy = services["caddy"]
        self.assertRegex(caddy, r"app:\s+condition: service_healthy")
        self.assertIn('"80:80"', caddy)
        self.assertIn('"443:443"', caddy)

        redis = services["redis"]
        self.assertIn(r'REDISCLI_AUTH=\"$$REDIS_PASSWORD\" redis-cli ping | grep -q' + " '^PONG$'", redis)
        self.assertIn(r'exec redis-server --requirepass \"$$REDIS_PASSWORD\"', redis)

        mongo = services["mongo"]
        self.assertIn('image: "mongo:9.0.2"', mongo)
        self.assertIn("mongosh --quiet --host mongo", mongo)
        self.assertIn("db.runCommand({ping: 1}).ok", mongo)

    def test_cd_workflow_replaces_env_uses_digest_and_verifies_running_revision(self):
        text = CD_WORKFLOW.read_text()
        self.assertIn("workflow_dispatch:", text)
        self.assertNotIn("push:", text)
        self.assertNotIn("pull_request:", text)
        self.assertNotIn(":latest", text)
        self.assertNotIn(">> .env", text)
        self.assertNotIn("touch .env", text)
        self.assertNotIn("docker compose --project-directory . --env-file .env -f deploy/docker-compose.yml down", text)

        for expected in (
            "org.opencontainers.image.revision=${IMAGE_REVISION}",
            "digest: ${{ steps.publish.outputs.digest }}",
            "revision: ${{ steps.publish.outputs.revision }}",
            'git checkout --detach "$image_revision"',
            'test "$(git rev-parse HEAD)" = "$image_revision"',
            'docker pull "$deploy_image"',
            "sh scripts/write-production-env.sh .env <<'__SMALLCHOP_ENV_EOF__'",
            'APP_IMAGE="$deploy_image" docker compose --project-directory . --env-file .env -f deploy/docker-compose.yml config --quiet',
            'APP_IMAGE="$deploy_image" docker compose --project-directory . --env-file .env -f deploy/docker-compose.yml up -d --wait --wait-timeout 180',
            'test "$running_image_id" = "$pulled_image_id"',
            'test "$running_revision" = "$image_revision"',
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, text)

    def test_env_examples_and_ci_cover_production_requirements(self):
        prod_example = PROD_ENV_EXAMPLE.read_text()
        self.assertIn("PUBLIC_BASE_URL=", prod_example)
        self.assertIn("APP_IMAGE=", prod_example)

        gha_example = GHA_ENV_EXAMPLE.read_text()
        self.assertIn("PUBLIC_BASE_URL", gha_example)

        ci = CI_WORKFLOW.read_text()
        self.assertIn("sh -n scripts/write-production-env.sh", ci)
        self.assertIn("-f deploy/docker-compose.yml config --quiet", ci)


if __name__ == "__main__":
    unittest.main()
