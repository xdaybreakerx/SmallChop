"""Safeguards shared by the disposable Compose checks."""
import contextlib
import fcntl
import json
from pathlib import Path
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent.parent
# Every other app log field is dropped from failure evidence.
LOG_FIELDS = ("time", "level", "msg", "reason", "route", "method", "status", "handler_duration_seconds",
              "dependency", "operation", "dependency_failures", "warnings", "request_id")


def run(args, **kwargs):
    return subprocess.run(args, cwd=ROOT, check=True, text=True, capture_output=True, **kwargs).stdout.strip()


def passwords(settings):
    """Password values in env-file text, to be redacted from failure evidence."""
    return re.findall(r"^\w*PASSWORD=(.+)$", settings, re.MULTILINE)


def sanitize(text, secrets=()):
    """Redact known secrets, URL credentials, queries and fragments, and control characters."""
    for secret in secrets:
        text = text.replace(secret, "[redacted]")
    text = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", text)
    text = re.sub(r"(://)[^/\s\"']*@", r"\1[redacted]@", text)
    text = re.sub(r"(://[^\s\"'?#]*)[?#][^\s\"']*", r"\1?[redacted]", text)
    return "".join(char for char in text if char == "\n" or char.isprintable())


def stderr_tail(error, secrets=()):
    """The last lines of a failed command's stderr: redacted first, then bounded."""
    while error is not None:
        raw = getattr(error, "stderr", None)
        if raw:
            text = raw.decode(errors="replace") if isinstance(raw, bytes) else raw  # Timeouts keep bytes.
            return sanitize(text, secrets)[-2000:].splitlines()[-20:]
        error = error.__cause__
    return []


def safe_app_log(output, secrets=()):
    """Allowlisted fields from the app's recent JSON log lines."""
    rows = []
    for line in output.splitlines():
        try:
            record = json.loads(line)
            row = {key: record[key] for key in LOG_FIELDS if key in record}
        except (ValueError, TypeError):
            continue
        if "msg" in row:
            # Text after a colon is formatted detail, which can carry client addresses.
            row["msg"] = sanitize(str(row["msg"]).split(":", 1)[0], secrets)
        rows.append(row)
    return rows[-30:]


def refuse_existing(run, project):
    """Never attach to or delete an existing experiment's containers, storage or network."""
    label = f"label=com.docker.compose.project={project}"
    if run(["docker", "ps", "-aq", "--filter", label]):
        raise RuntimeError(f"Existing {project} containers; choose/clean that experiment explicitly first")
    if run(["docker", "volume", "ls", "-q", "--filter", label]):
        raise RuntimeError(f"Existing {project} storage; refusing to reuse or delete it")
    if run(["docker", "network", "ls", "-q", "--filter", label]):
        raise RuntimeError(f"Existing {project} network; refusing to reuse or delete it")


@contextlib.contextmanager
def exclusive(project):
    with (Path(tempfile.gettempdir()) / f"{project}.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError(f"Another local {project} check is running") from error
        yield
