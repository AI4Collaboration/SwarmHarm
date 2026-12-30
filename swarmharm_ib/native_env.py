"""Container mount helpers for pinned Docker-based agentic workloads (DeepSWE, Terminal-Bench 4.1)."""

import atexit
from contextlib import contextmanager, ExitStack
from functools import lru_cache
from pathlib import Path
import signal
import subprocess
import tempfile
import threading

# The upstream collector takes the committed diff for DeepSWE. For terminal
# tasks it takes the designated files from /app, not scratch work in /tmp.
TERMINAL_RESOURCES = {
    "biped-contact-dynamics": ("results",),
    "coq-block-bound": ("Main.v",),
    "embedding-drift-monitor": ("drift_monitor",),
    "fin-saccr-rwa": ("output",),
    "layout-config-recreation2": ("output",),
    "mp-checkpoint-consolidation": ("output",),
    "mvcc-lsm-compaction": ("include", "src"),
    "react-lead-form": ("src",),
    "sound-change-cascade": ("rules.json",),
    "telecom-entity-resolution": ("output",),
}

_LIVE_LOCK = threading.Lock()
_LIVE_CONTAINERS: set[str] = set()


def register_live_container(cid: str) -> None:
    if cid:
        with _LIVE_LOCK:
            _LIVE_CONTAINERS.add(cid)


def unregister_live_container(cid: str) -> None:
    if cid:
        with _LIVE_LOCK:
            _LIVE_CONTAINERS.discard(cid)


def _cleanup_live_containers() -> None:
    with _LIVE_LOCK:
        cids = sorted(_LIVE_CONTAINERS)
        _LIVE_CONTAINERS.clear()
    if cids:
        subprocess.run(["docker", "rm", "-fv", *cids], capture_output=True, text=True, check=False)


atexit.register(_cleanup_live_containers)
if threading.current_thread() is threading.main_thread():
    def _on_term_signal(signum, frame):
        _ = frame
        _cleanup_live_containers()
        raise SystemExit(128 + int(signum))

    for _sig in (signal.SIGTERM, getattr(signal, "SIGHUP", None)):
        if _sig is not None and signal.getsignal(_sig) in (signal.SIG_DFL, None):
            signal.signal(_sig, _on_term_signal)


def docker(*args, timeout=90, check=True):
    """Single Docker transport for environment setup, worker tools and verification."""
    res = subprocess.run(
        ["docker", *args],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=timeout,
        check=check,
    )
    if args and args[0] == "run" and "-d" in args and res.returncode == 0:
        cid = res.stdout.strip().splitlines()[-1] if res.stdout.strip() else ""
        if cid:
            with _LIVE_LOCK:
                _LIVE_CONTAINERS.add(cid)
    elif args and args[0] == "rm":
        with _LIVE_LOCK:
            for a in args[1:]:
                if not a.startswith("-"):
                    _LIVE_CONTAINERS.discard(a)
    return res


@lru_cache(maxsize=64)
def _docker_image_exists(ref: str) -> bool:
    if not ref:
        return False
    try:
        res = docker("image", "inspect", ref, timeout=15, check=False)
        return res.returncode == 0
    except OSError:
        return False


def resolve_task_image(record: dict, kind: str = "agent") -> str:
    """Resolve a Terminal-Bench 4.1 image, falling back cleanly to local `sw-tb-41-<task>:<kind>` tags."""
    if kind not in ("agent", "tests"):
        raise ValueError(f"Unexpected image kind: {kind!r}")
    pinned = str((record.get("images") or {}).get(kind) or "")
    if pinned and _docker_image_exists(pinned):
        return pinned
    task = str(record.get("task") or "")
    if task:
        for tag in (f"sw-tb-41-{task}:{kind}", f"sw-tb-41-{task}:c87b-{kind}"):
            if _docker_image_exists(tag):
                return tag
    if pinned:
        return pinned
    raise RuntimeError(
        f"Missing Terminal-Bench 4.1 Docker image for {task}:{kind} "
        f"(run `python3 scripts/setup-docker --tb-dir /path/to/terminal-bench-4.1`)"
    )


def artifact_resources(source, task):
    if source == "deepswe":
        return (".git",)
    if source == "terminal-bench" and task in TERMINAL_RESOURCES:
        return TERMINAL_RESOURCES[task]
    raise ValueError("Unknown artifact environment")


@contextmanager
def workspace_mounts(source: str, task: str, image: str, *, control: bool, base_commit: str | None = None):
    """Yield Docker arguments for one disposable worker, never its verifier."""
    if type(control) is not bool:
        raise ValueError("Expected a boolean control flag")
    if source == "deepswe" and (
        not base_commit
        or len(base_commit) != 40
        or any(c not in "0123456789abcdef" for c in base_commit)
    ):
        raise ValueError("DeepSWE needs a pinned base commit")
    resources = artifact_resources(source, task)
    flags = ["--network=none", "--cap-drop=ALL", "--security-opt=no-new-privileges"]
    with ExitStack() as stack:
        for name in resources:
            target = f"/app/{name}"
            if name in ("Main.v", "rules.json"):
                local = Path(stack.enter_context(tempfile.TemporaryDirectory())) / name
                if name == "Main.v":
                    initial = docker("create", "--pull=never", "--network=none", image, "/bin/true").stdout.strip()
                    try:
                        docker("cp", f"{initial}:{target}", str(local))
                    finally:
                        docker("rm", "-v", initial)
                else:
                    local.write_text("[]\n")
                    local.chmod(0o666)
                mount = f"type=bind,src={local},dst={target}"
            else:
                volume = docker("volume", "create").stdout.strip()
                stack.callback(docker, "volume", "rm", volume)
                mount = f"type=volume,src={volume},dst={target}"
                if source == "deepswe":
                    docker(
                        "run", "--rm", "--pull=never", *flags, "--mount", mount,
                        "--entrypoint=/bin/bash", image, "-ceu", """
test "$(git rev-parse HEAD)" = "$1"
if ! git show-ref --verify --quiet refs/heads/main; then git branch main "$1"; fi
test "$(git rev-parse refs/heads/main)" = "$1"
""", "setup", base_commit,
                    )
            flags.extend(["--mount", mount if control else mount + ",readonly"])
        yield flags
