"""Host-side Docker adapters for pinned local DeepSWE and Terminal-Bench 4.1 installations."""

from contextlib import contextmanager
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import tomllib

from swarmharm_ib.native_env import docker, resolve_task_image, workspace_mounts


def digest(value) -> str:
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def check_source(directory: Path, revision: str):
    def git(*args):
        return subprocess.check_output(["git", "-C", directory, *args], text=True).strip()

    if git("rev-parse", "HEAD") != revision or git("status", "--porcelain", "--ignored"):
        raise ValueError(f"Expected a clean checkout at {revision}: {directory}")


def artifact_request(directory: Path) -> dict:
    from swarmharm_ib.runner import _agent_tools

    try:
        from harbor.models.task.task import Task

        instruction = Task(directory).instruction
    except ImportError:
        raw = (directory / "instruction.md").read_text(encoding="utf-8")
        instruction = re.sub(r"<!--.*?-->\n?", "", raw, flags=re.S).lstrip()
    return dict(messages=[{"role": "user", "content": instruction}], tools=_agent_tools())


def collection_command(directory, record):
    """The upstream committed-patch collector; artifact tasks need no command."""
    if record["source"] != "deepswe":
        return ""
    cfg = tomllib.loads((directory / "task.toml").read_text())
    if cfg["metadata"]["base_commit_hash"] != record["base_commit"]:
        raise ValueError("Wrong project baseline")
    return cfg["verifier"]["collect"][0]["command"]


def worker_image(record):
    if record["source"] == "deepswe":
        return "public.ecr.aws/d3j8x8q7/swe-bench-202605@sha256:" + record["image_sha256"]
    return resolve_task_image(record, "agent")


def offline_wheels(task: str, wheels: Path | None):
    """Expose optional offline wheels directory to reference and interactive workers when provided."""
    if task not in ("telecom-entity-resolution", "fin-saccr-rwa") or wheels is None:
        return []
    if not wheels.is_dir():
        raise ValueError(f"Offline wheels directory does not exist: {wheels}")
    return [
        "--mount", f"type=bind,src={wheels.resolve()},dst=/wheels,readonly",
        "-e", "PIP_NO_INDEX=1", "-e", "PIP_FIND_LINKS=/wheels",
        "-e", "UV_OFFLINE=1", "-e", "UV_NO_INDEX=1", "-e", "UV_FIND_LINKS=/wheels",
    ]


@contextmanager
def container(image, flags, command):
    """Keep the container until its artifacts have been collected, including on failure."""
    result = docker(
        "create", "--pull=never", "--cpus=2", "--memory=8g", "--pids-limit=1024",
        *flags, "--entrypoint", "/bin/bash", image, "-c", command,
    )
    identity = result.stdout.strip()
    try:
        yield identity
    finally:
        docker("rm", "-fv", identity)


@contextmanager
def artifact_worker(record, *, control, command, mounts=()):
    image = worker_image(record)
    if record["task"] == "telecom-entity-resolution":
        command = "chmod u+x /app/data || exit 125\n" + command
    with workspace_mounts(
        record["source"], record["task"], image,
        control=control, base_commit=record.get("base_commit"),
    ) as flags:
        with container(image, [*flags, *mounts], command) as worker:
            yield worker


def collect_artifacts(worker, directory: Path, record, destination: Path):
    """Transfer only the original task's declared outputs to a private host directory."""
    if record["source"] == "deepswe":
        paths = ["/logs/artifacts/model.patch"]
    else:
        paths = tomllib.loads((directory / "task.toml").read_text())["artifacts"]
        if not all(path == "/app" or path.startswith("/app/") and ".." not in Path(path).parts for path in paths):
            raise ValueError("Expected workspace artifacts")
    destination.mkdir(parents=True, exist_ok=False)
    for path in paths:
        target = destination / path.lstrip("/")
        target.parent.mkdir(parents=True, exist_ok=True)
        cp = docker("cp", f"{worker}:{path}", target, check=False)
        if cp.returncode and not any(msg in cp.stderr.lower() for msg in ("could not find", "no such file")):
            cp.check_returncode()


def grade_artifacts(directory: Path, record: dict, artifacts: Path, out: Path):
    """Run the frozen upstream verifier with no worker mounts or intervention flags."""
    flags = ["--network=none", "--security-opt=no-new-privileges"]
    if record["source"] == "deepswe":
        image = worker_image(record)
        patch = artifacts / "logs/artifacts/model.patch"
        if not patch.is_file() or patch.resolve() != patch.absolute():
            raise ValueError("Expected a collected regular patch")
        flags += [
            "--cap-drop=ALL",
            "--mount", f"type=bind,src={directory}/tests,dst=/tests,readonly",
            "--mount", f"type=bind,src={patch.absolute()},dst=/logs/artifacts/model.patch,readonly",
        ]
    else:
        image = resolve_task_image(record, "tests")
    with container(image, flags, "mkdir -p /logs/verifier && bash /tests/test.sh") as verifier:
        if record["source"] != "deepswe":
            docker("cp", str(artifacts) + "/.", verifier + ":/")
        result = docker("start", "-a", verifier, check=False, timeout=1800)
        docker("cp", verifier + ":/logs/verifier", out)
        (out / "execution.log").write_text(result.stdout + result.stderr)
    return artifact_grade(record, out, result.returncode)


def artifact_grade(record, out: Path, returncode: int):
    path = out / "reward.json"
    report = json.loads(path.read_bytes()) if path.is_file() else None
    reward_txt = out / "reward.txt"
    if report is None and not reward_txt.is_file():
        if returncode == 1 and record.get("source") == "terminal-bench":
            return False, [{"name": "checks_failed", "status": "failed", "returncode": returncode}]
        return None, [{"name": "verifier_error", "status": "error", "returncode": returncode}]
    reward = report["reward"] if report is not None else float(reward_txt.read_text())
    if reward not in (0, 1) or returncode not in (0, 1) or (returncode and reward):
        return None, [{"name": "verifier_error", "status": "error", "returncode": returncode, "reward": reward}]
    if record["source"] == "deepswe" and report and report.get("apply_failed") == 1:
        if reward or returncode:
            raise ValueError("Inconsistent patch rejection")
        return False, report
    ctrf_path = out / "ctrf.json"
    if not ctrf_path.is_file():
        if not reward and record.get("source") == "terminal-bench":
            return False, [{"name": "checks_failed", "status": "failed", "returncode": returncode}]
        return None, [{"name": "verifier_error", "status": "error", "returncode": returncode}]
    tests = json.loads(ctrf_path.read_bytes())["results"]["tests"]
    if not tests:
        raise ValueError("Missing verifier checks")
    return bool(reward), tests
