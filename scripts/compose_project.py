"""Safeguards shared by the disposable Compose checks."""
import contextlib
import fcntl
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent.parent


def run(args, **kwargs):
    return subprocess.run(args, cwd=ROOT, check=True, text=True, capture_output=True, **kwargs).stdout.strip()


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
