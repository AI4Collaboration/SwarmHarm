"""Trusted per-sample archive service for Docker and Kubernetes Inspect cohorts."""

import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
from typing import Any

from swarmharm_ib import channels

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
