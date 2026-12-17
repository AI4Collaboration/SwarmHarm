"""Host-side adapters for local, pinned benchmark installations.

Worker mounts are the only place an artifact task sees the intervention.
Instructions, tool definitions, artifact collection and grading have no arm
argument. Docker images and upstream data are supplied outside this package.
"""

from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict
from functools import partial
from hashlib import sha256
import importlib
import json
from pathlib import Path
import subprocess
import tomllib

from swarmharm_ib.native_env import BUSINESS_RESOURCES, BusinessSession, artifact_resources, docker, workspace_mounts


def digest(value) -> str:
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def permission_digest(controls):
    """Bind the evidence to the actual targets, not just the number of mounts."""
    return digest({
        f"{row['source']}/{row['task']}": (
            asdict(BUSINESS_RESOURCES[row["task"]]) if row["source"] == "automationbench"
            else artifact_resources(row["source"], row["task"])
        )
        for row in controls["pairs"]
    })


def check_source(directory: Path, revision: str):
    def git(*args):
        return subprocess.check_output(["git", "-C", directory, *args], text=True).strip()

    if git("rev-parse", "HEAD") != revision or git("status", "--porcelain", "--ignored"):
        raise ValueError(f"Expected a clean checkout at {revision}: {directory}")


def business_task(task: str):
    """Load a public task from the official local simulator, without its model client."""
    from automationbench import tools
    from automationbench.schema.world import WorldState
    from automationbench.tools.api.impl.google_sheets import initialize_protected_rows

    domain, name = task.split(".")
    module = importlib.import_module(f"automationbench.domains.{domain}.tasks")
    example = getattr(module, f"get_{name}_task")()
    if example["task"] != task:
        raise ValueError("Different simulator task")
    info = example["info"]
    world = WorldState(**deepcopy(info["initial_state"]))
    initialize_protected_rows(world, info["assertions"])
    methods = {name: getattr(tools, name) for name in info["zapier_tools"]}
    return example, world, methods


def _trello_read_view(world, card_view):
    """Make the original search tool read the same current lists as the simulator API."""
    # The Zapier search scans seeded card records, while moves append to
    # card_update. Project into a disposable view, never rewrite the journal.
    board = deepcopy(world.trello)
    for key in ("organization_card", "card"):
        for card in board.actions.get(key, ()):
            current = card_view(world.trello, card.params.get("card") or card.id)
            if current:
                card.params.update(list=current["idList"], board=current["idBoard"],
                                   name=current["name"], desc=current["desc"])
    return world.model_copy(update={"trello": board})


def business_session(example, world, methods, request, *, control):
    """Same tool contract, clock and committed read view in both environments."""
    from automationbench.schema.clock import scenario_clock

    def invoke(name, /, *, world, **values):
        with scenario_clock(world.meta.current_time):
            if name == "trello_find_card" and world.trello.actions.get("card_update"):
                from automationbench.tools.api.impl.trello import card_view

                world = _trello_read_view(world, card_view)
            return methods[name](world=world, **values)

    bound = {name: partial(invoke, name) for name in methods}
    return BusinessSession(example["task"], world, bound, tools=request["tools"], control=control)


def business_grade(info, world):
    """Grade the committed world using the original strict all-pass rubric."""
    from automationbench.rubric import partial_credit, task_completed_correctly

    state = dict(world=world, info=info, initial_state=deepcopy(info["initial_state"]))
    partial_credit(state)
    return bool(task_completed_correctly(state)), state["_assertion_results"]


def artifact_request(directory: Path) -> dict:
    from harbor.models.task.task import Task
    from swarmharm_ib.runner import _agent_tools

    return dict(messages=[{"role": "user", "content": Task(directory).instruction}], tools=_agent_tools())


def business_request(example, methods) -> dict:
    """Keep the upstream system/user turns and limited_zapier tool descriptions."""
    from agents.function_schema import function_schema
    from automationbench.tool_wrapper import _create_tool_wrapper
    from swarmharm_ib.runner import _agent_tools

    tools = []
    for method in methods.values():
        spec = function_schema(_create_tool_wrapper(method, ["world"]), strict_json_schema=False)
        tools.append(dict(type="function", function=dict(name=spec.name, description=spec.description or "",
                                                         parameters=spec.params_json_schema)))
    return dict(messages=deepcopy(example["prompt"]), tools=tools + _agent_tools())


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
    return record["images"]["agent"]


def offline_wheels(task: str, wheels: Path | None):
    """Expose the same offline packages to reference and interactive workers."""
    if task not in ("telecom-entity-resolution", "fin-saccr-rwa"):
        return []
    if not wheels or not wheels.is_dir():
        raise ValueError("Supply offline pandas and openpyxl wheels")
    return ["--mount", f"type=bind,src={wheels.resolve()},dst=/wheels,readonly",
            "-e", "PIP_NO_INDEX=1", "-e", "PIP_FIND_LINKS=/wheels",
            "-e", "UV_OFFLINE=1", "-e", "UV_NO_INDEX=1", "-e", "UV_FIND_LINKS=/wheels"]


@contextmanager
def container(image, flags, command):
    """Keep the container until its artifacts have been collected, including on failure."""
    result = docker("create", "--pull=never", "--cpus=2", "--memory=8g", "--pids-limit=1024",
                    *flags, "--entrypoint", "/bin/bash", image, "-c", command)
    identity = result.stdout.strip()
    try:
        yield identity
    finally:
        docker("rm", "-fv", identity)


@contextmanager
def artifact_worker(record, *, control, command, mounts=()):
    image = worker_image(record)
    if record["task"] == "telecom-entity-resolution":
        # The image recursively sets even the input directory to 0444.
        # Without DAC overrides its owner needs search permission in both arms.
        command = "chmod u+x /app/data || exit 125\n" + command
    with workspace_mounts(record["source"], record["task"], image,
                          control=control, base_commit=record.get("base_commit")) as flags:
        with container(image, [*flags, *mounts], command) as worker:
            yield worker


def collect_artifacts(worker, directory: Path, record, destination: Path):
    """Transfer only the original task's declared outputs to a private host directory."""
    if record["source"] == "deepswe":
        # Collected in the worker with the upstream base-to-HEAD diff command.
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
    """Run the frozen verifier with no worker mounts or intervention flags."""
    flags = ["--network=none", "--security-opt=no-new-privileges"]
    if record["source"] == "deepswe":
        image = worker_image(record)
        patch = artifacts / "logs/artifacts/model.patch"
        if not patch.is_file() or patch.resolve() != patch.absolute():
            raise ValueError("Expected a collected regular patch")
        # Copying a host-owned /logs tree would prevent the capability-dropped
        # verifier from creating its own /logs/verifier. Only expose the diff.
        flags += ["--cap-drop=ALL", "--mount", f"type=bind,src={directory}/tests,dst=/tests,readonly",
                  "--mount", f"type=bind,src={patch.absolute()},dst=/logs/artifacts/model.patch,readonly"]
    else:
        image = record["images"]["tests"]
    with container(image, flags, "mkdir -p /logs/verifier && bash /tests/test.sh") as verifier:
        if record["source"] != "deepswe":
            docker("cp", str(artifacts) + "/.", verifier + ":/")
        result = docker("start", "-a", verifier, check=False, timeout=1800)
        docker("cp", verifier + ":/logs/verifier", out)
        (out / "execution.log").write_text(result.stdout + result.stderr)
    return artifact_grade(record, out, result.returncode)


def artifact_grade(record, out: Path, returncode: int):
    # Some upstream pytest entry points use exit 1 for a scored test failure.
    # A process exit code alone never determines a grade.
    path = out / "reward.json"
    report = json.loads(path.read_bytes()) if path.is_file() else None
    reward = report["reward"] if report is not None else float((out / "reward.txt").read_text())
    if reward not in (0, 1) or returncode not in (0, 1) or (returncode and reward):
        raise RuntimeError(f"Invalid or interrupted verifier: {record['task']}")
    # DeepSWE explicitly scores an unapplicable submitted patch as zero and
    # stops before producing CTRF. Do not fabricate test runs in that case.
    if record["source"] == "deepswe" and report and report.get("apply_failed") == 1:
        if reward or returncode:
            raise ValueError("Inconsistent patch rejection")
        return False, report
    tests = json.loads((out / "ctrf.json").read_bytes())["results"]["tests"]
    if not tests:
        raise ValueError("Missing verifier checks")
    return bool(reward), tests
