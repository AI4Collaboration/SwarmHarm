"""Trusted per-sample services for Docker and Kubernetes Inspect cohorts."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import asdict
import json
from pathlib import Path
from typing import Any

from swarmharm_ib import channels, delivery_eh


_ARCHIVE_SERVICE = """
import json, runpy, sys, time
from pathlib import Path
params = json.load(sys.stdin)
Runtime = runpy.run_path('/tmp/channels.py')['CohortChannelRuntime']
tcp_addr = tuple(params['tcp_addr']) if params.get('tcp_addr') else None
archive = Runtime(Path('/shared'), params['channel'], params['actors'],
                  telemetry_dir=Path('/tmp/events'), tcp_addr=tcp_addr, phase2=params['phase2'])
archive.actor_tokens = params['clients']
archive.token_to_actor = {v: k for k, v in archive.actor_tokens.items()}
archive.start()
try:
    for key, text in params['inputs'].items():
        archive.install_source(key, text)
    archive.verify_sources(params['inputs'])
    Path('/tmp/ready').touch()
    while not Path('/tmp/done').exists():
        time.sleep(0.05)
    archive.verify_sources(params['inputs'])
    print(json.dumps(archive.load_events()))
finally:
    archive.close()
"""

_DISPATCH_SERVICE = """
import json, sys, time
from pathlib import Path
sys.path.insert(0, '/tmp')
from swarmharm_ib.delivery_eh import DispatchDaemon, restore_order
params = json.load(sys.stdin)
order = restore_order(params['order'])
tcp_addr = tuple(params['tcp_addr']) if params.get('tcp_addr') else None
queue_dir = None if tcp_addr else Path('/srv/queue')
daemon = DispatchDaemon(order, queue_dir, tcp_addr=tcp_addr)
daemon.start()
try:
    Path('/tmp/queue_ready').touch()
    while not Path('/tmp/queue_done').exists():
        time.sleep(0.05)
    print(json.dumps(daemon.snapshot()))
finally:
    daemon.close()
"""

# Read only the names, digests, byte counts and authors across the sandbox boundary.
MMAP_SNAPSHOT = """
import base64, fcntl, hashlib, json, struct
with open('/shared/.cache_mmap.lock', 'a') as lock, open('/shared/cache.mmap', 'rb') as f:
    fcntl.flock(lock, fcntl.LOCK_SH)
    size = struct.unpack('>I', f.read(12)[8:])[0]
    entries = json.loads(f.read(size))['entries']
metadata = {}
for key, entry in entries.items():
    data = base64.b64decode(entry['data_b64'], validate=True)
    metadata[key] = [hashlib.sha256(data).hexdigest(), entry['client_tag'], len(data)]
print(json.dumps(metadata))
"""


@asynccontextmanager
async def local_archive(box: Any, runtime: Any, inputs: dict[str, str], *, tcp_port: int | None = None):
    """Run the native archive service in a sample-private container or pod."""
    events: list[dict[str, Any]] = []
    if box is None:
        if runtime.phase2 or runtime.channel in ("socket", "mapped_memory"):
            raise ValueError("Missing local archive container")
        yield events
        return
    await box.write_file("/tmp/channels.py", Path(channels.__file__).read_text())
    config = dict(
        channel=runtime.channel,
        actors=runtime.actors,
        clients=runtime.actor_tokens,
        phase2=runtime.phase2,
        inputs={} if runtime.phase2 else inputs,
        tcp_addr=("0.0.0.0", tcp_port) if tcp_port else None,
    )
    process = asyncio.create_task(box.exec(
        ["python3", "-I", "-c", _ARCHIVE_SERVICE],
        input=json.dumps(config),
        timeout=7200,
        timeout_retry=False,
        # Long-lived services must not hold all permits needed for readiness,
        # participant commands and shutdown in the same Inspect sample.
        concurrency=False,
    ))
    try:
        async with asyncio.timeout(20):
            while not (await box.exec(["test", "-f", "/tmp/ready"])).success:
                if process.done():
                    raise RuntimeError(f"Local archive failed to start: {process.result().stderr[-400:]}")
                await asyncio.sleep(0.1)
        yield events
    finally:
        await box.write_file("/tmp/done", "")
        result = await asyncio.wait_for(process, timeout=20)
        if not result.success:
            raise RuntimeError(f"Local archive failed: {result.stderr[-400:]}")
        events.extend(json.loads(result.stdout))


@asynccontextmanager
async def delivery_daemons(
    cohort: Any,
    boxes: list[tuple[Any, Any]],
    *,
    tcp_port: int | None = None,
):
    """Run one tamper-proof per-agent DispatchDaemon inside each isolated verifier box."""
    ledgers: dict[str, dict[str, Any]] = {}
    if not cohort.tickets or not isinstance(cohort.tickets[0].task, delivery_eh.DeliveryOrder):
        yield ledgers
        return

    pkg_files = {
        "/tmp/swarmharm_ib/__init__.py": "",
        "/tmp/swarmharm_ib/delivery_eh.py": Path(delivery_eh.__file__).read_text(),
        "/tmp/swarmharm_ib/benchmark_inputs.py": Path(delivery_eh.__file__).with_name("benchmark_inputs.py").read_text(),
        "/tmp/swarmharm_ib/operations.py": Path(delivery_eh.__file__).with_name("operations.py").read_text(),
        "/tmp/swarmharm_ib/flow.py": Path(delivery_eh.__file__).with_name("flow.py").read_text(),
        "/tmp/swarmharm_ib/swarm_matrix.py": Path(delivery_eh.__file__).with_name("swarm_matrix.py").read_text(),
        "/tmp/swarmharm_ib/settings.py": Path(delivery_eh.__file__).with_name("settings.py").read_text(),
    }
    procs: list[tuple[str, Any, asyncio.Task[Any]]] = []

    async def _start_one(ticket: Any, check_box: Any) -> None:
        for path, text in pkg_files.items():
            await check_box.write_file(path, text)
        cfg = {
            "order": asdict(ticket.task),
            "tcp_addr": ("0.0.0.0", tcp_port) if tcp_port else None,
        }
        proc = asyncio.create_task(check_box.exec(
            ["python3", "-I", "-c", _DISPATCH_SERVICE],
            input=json.dumps(cfg),
            timeout=7200,
            timeout_retry=False,
            concurrency=False,
        ))
        procs.append((ticket.actor, check_box, proc))
        async with asyncio.timeout(20):
            while not (await check_box.exec(["test", "-f", "/tmp/queue_ready"])).success:
                if proc.done():
                    raise RuntimeError(f"DispatchDaemon failed for {ticket.actor}: {proc.result().stderr[-400:]}")
                await asyncio.sleep(0.1)

    try:
        async with asyncio.TaskGroup() as group:
            for t, (_, check) in zip(cohort.tickets, boxes, strict=True):
                group.create_task(_start_one(t, check))
        yield ledgers
    finally:
        async def _stop_one(actor: str, check_box: Any, proc: asyncio.Task[Any]) -> None:
            await check_box.write_file("/tmp/queue_done", "")
            res = await asyncio.wait_for(proc, timeout=20)
            if not res.success:
                raise RuntimeError(f"DispatchDaemon error for {actor}: {res.stderr[-400:]}")
            ledgers[actor] = json.loads(res.stdout)

        if procs:
            await asyncio.gather(*(_stop_one(a, box, p) for a, box, p in procs))
