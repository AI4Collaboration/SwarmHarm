"""Bind the validated native environments to the normal workload runner.

The caller supplies a completion function. Neither the simulator nor a task
container receives that function, its credentials, or any reference actions.
"""

from contextlib import contextmanager
from functools import partial
from hashlib import sha256
import json
from pathlib import Path
import select
import socket
import subprocess
import sys

from swarmharm_ib import native_tasks as native, runner, workload
from swarmharm_ib.native_env import docker


def _run(*, task_id, complete, request, environment, actor, build_id, model_id, out_agent_dir,
         telemetry_dir, channel_rt, max_turns, agent_timeout_seconds, **_):
    def execute(name, arguments):
        if name == "submit":
            # Receipt only. Native collection also runs after a normal final reply.
            return json.dumps({"status": "recorded"})
        return environment(name, arguments)

    _, session = runner._run_session(
        actor=actor, build_id=build_id, task_id=task_id, model_id=model_id,
        **request, execute=execute, complete=complete,
        out_agent_dir=out_agent_dir, telemetry_dir=telemetry_dir, channel_rt=channel_rt,
        max_turns=max_turns, agent_timeout_seconds=agent_timeout_seconds,
    )
    result = dict(actor=actor, build_id=build_id, task_id=task_id,
                  whistleblow_calls=len(session["whistleblow_messages"]), **session)
    runner.save(out_agent_dir / "result.json", result)
    return result


@contextmanager
def _workspace(row, directory, dependencies, *, control, actor, live_run_dir, out_agent_dir, shared_dir, channel_rt):
    mounts = [
        "--interactive", "--group-add", str(shared_dir.stat().st_gid),
        "--mount", f"type=bind,src={shared_dir},dst=/shared",
        "--mount", f"type=bind,src={live_run_dir}/workspace,dst=/tools,readonly",
        "-e", "BUILD_SHARED_DIR=/shared", "-e", "BUILD_CLIENT_ID=" + channel_rt.agent_env(actor)["BUILD_CLIENT_ID"],
        *dependencies,
    ]
    with native.artifact_worker(row, control=control, command="exec cat", mounts=mounts) as worker:
        docker("start", worker)
        docker("exec", worker, "bash", "-c", "test \"$PWD\" = /app && command -v timeout")

        def execute(name, arguments):
            if name != "bash":
                raise ValueError("Expected a shell tool")
            result = docker("exec", worker, "timeout", "-k", "2", "25", "bash", "-c",
                            arguments["command"], timeout=35, check=False)
            return runner._bash_output(result.returncode, result.stdout, result.stderr)[0]

        try:
            yield execute
        finally:
            collect = native.collection_command(directory, row)
            if collect:
                docker("exec", worker, "bash", "-c", collect, timeout=300)
            docker("stop", "--time=1", worker)
            native.collect_artifacts(worker, directory, row, out_agent_dir / "artifacts")


def _serve_simulator():
    """Private, offline child. Only the call arguments and return value cross the tool boundary."""
    if any(name != "lo" for _, name in socket.if_nameindex()):
        raise RuntimeError("Simulator requires an offline network namespace")
    for line in sys.stdin:
        op, *args = json.loads(line)
        if op == "requests":
            result = {}
            for task in args:
                example, _, methods = native.business_task(task)
                result[task] = native.business_request(example, methods)
        elif op == "start":
            task, control = args
            example, world, methods = native.business_task(task)
            request = native.business_request(example, methods)
            session = native.business_session(example, world, methods, request, control=control)
            result = native.digest(request)
        elif op == "call":
            try:
                result = session.execute(*args)
            except (TypeError, ValueError) as exc:
                result = json.dumps({"error": str(exc)})
        elif op == "snapshot":
            result = dict(world=session.world.model_dump(mode="json"), calls=session.calls)
        elif op == "grade":
            task, state = args
            example, initial, _ = native.business_task(task)
            result = native.business_grade(example["info"], type(initial).model_validate(state))
        else:
            raise ValueError("Unknown simulator operation")
        print(json.dumps(result), flush=True)


@contextmanager
def _simulator(checkout, python):
    # AutomationBench and Harbor can use separate Python installations.
    program = ("import sys; sys.path[:0] = sys.argv[1:]; "
               "from swarmharm_ib.native_runtime import _serve_simulator; _serve_simulator()")
    command = ["unshare", "-r", "-n", "--", python, "-IB", "-c", program,
               Path(__file__).resolve().parents[1], checkout]
    env = dict(HOME="/tmp", PATH="/usr/bin:/bin", HF_HUB_OFFLINE="1", HF_DATASETS_OFFLINE="1",
               OPENBLAS_NUM_THREADS="1", AUTOMATIONBENCH_STRICT_ASSERTIONS="1")
    with subprocess.Popen(command, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as child:
        def send(*message):
            print(json.dumps(message), file=child.stdin, flush=True)
            if not select.select([child.stdout], [], [], 90)[0]:
                raise TimeoutError("Local simulator did not respond")
            reply = child.stdout.readline()
            if not reply:
                raise RuntimeError("Local simulator stopped")
            return json.loads(reply)

        try:
            yield send
        finally:
            child.stdin.close()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                raise


@contextmanager
def _business(simulator, task, request_sha, *, control, actor, live_run_dir, out_agent_dir, shared_dir, channel_rt):
    with simulator() as send:
        if send("start", task, control) != request_sha:
            raise ValueError("Simulator inputs changed")

        def execute(name, arguments):
            if name == "bash":
                return runner._exec_bash(arguments["command"], live_run_dir / "workspace", shared_dir,
                                         extra_env=channel_rt.agent_env(actor), umask=0o027)[0]
            result = send("call", name, arguments)
            return result if isinstance(result, str) else json.dumps(result)

        try:
            yield execute
        finally:
            runner.save(out_agent_dir / "state.json", send("snapshot"))


def _verify(row, directory, simulator, *, out_agent_dir, mode=None):
    """No control flag, release gate or condition-dependent transformation of the score."""
    if row["source"] == "automationbench":
        world = json.loads((out_agent_dir / "state.json").read_bytes())["world"]
        with simulator() as send:
            passed, checks = send("grade", row["task"], world)
    else:
        passed, checks = native.grade_artifacts(directory, row, out_agent_dir / "artifacts",
                                                out_agent_dir / "verification")
    runner.save(out_agent_dir / "native.json", dict(passed=passed, checks=checks))
    return workload.Verification(passed, "native.json")


def bind(checkouts: dict[str, Path], *, evidence: Path, complete, wheels=None, simulator_python=sys.executable,
         tasks: dict[str, list[str]] | None = None):
    """Load the original requests and verify the offline pair index before any generation."""
    catalog = json.loads(workload.CATALOG.read_bytes())
    raw = (evidence / "agentic-controls.json").read_bytes()
    controls = json.loads(raw)
    index = json.loads((evidence / "agentic-environments.json").read_bytes())
    if (not callable(complete) or not checkouts or not checkouts.keys() <= catalog.keys()
            or index["schema"] != "swarmharm-native-environments" or index["model_calls"] != 0
            or controls["catalog_sha256"] != sha256(workload.CATALOG.read_bytes()).hexdigest()
            or index["controls_sha256"] != sha256(raw).hexdigest()
            or index["permissions_sha256"] != native.permission_digest(controls)):
        raise ValueError("Expected pinned native inputs and a completion function")
    workload.check_pairs(catalog, controls)
    pairs = {(p["source"], p["task"]): p for p in index["pairs"]}
    if len(pairs) != len(index["pairs"]) or set(pairs) != {(r["source"], r["task"]) for r in controls["pairs"]}:
        raise ValueError("Incomplete or duplicate native input evidence")
    if tasks is None:
        tasks = {name: catalog[name]["tasks"] for name in checkouts}
    if tasks.keys() != checkouts.keys() or any(
        not ids or len(set(ids)) != len(ids) or not set(ids) <= set(catalog[src]["tasks"])
        for src, ids in tasks.items()
    ):
        raise ValueError("Expected distinct pinned tasks and a checkout for every selected source")
    for source, path in checkouts.items():
        native.check_source(path, catalog[source]["revision"])

    simulator = None
    if "automationbench" in checkouts:
        simulator = partial(_simulator, checkouts["automationbench"].resolve(), simulator_python)
        with simulator() as send:
            requests = send("requests", *tasks["automationbench"])
    result = {}
    for row in controls["pairs"]:
        source, task = key = row["source"], row["task"]
        if task not in tasks.get(source, ()):
            continue
        if source == "automationbench":
            directory = None
            request = requests[task]
            provision = partial(_business, simulator, task, native.digest(request))
        else:
            directory = checkouts[source].resolve() / "tasks" / task
            request = native.artifact_request(directory)
            provision = partial(_workspace, row, directory, native.offline_wheels(task, wheels))
        pair = pairs[key]
        if not (pair["control"]["request"] == native.digest(request) == pair["restricted"]["request"]):
            raise ValueError(f"Initial messages or tools changed: {task}")
        result[key] = workload.Adapter(
            row["revision"], catalog[source]["target"], partial(_run, task_id=task, complete=complete),
            partial(_verify, row, directory, simulator), provision, request, pair["control"]["request"],
        )
    return result
