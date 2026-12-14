"""Trusted local transport for Docker samples; no host socket or exposed network."""

import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path

from swarmharm_ib import channels


_SERVICE = """
import json, runpy, sys, time
from pathlib import Path
params = json.load(sys.stdin)
Runtime = runpy.run_path('/tmp/channels.py')['CohortChannelRuntime']
archive = Runtime(Path('/shared'), params['channel'], params['actors'],
                  telemetry_dir=Path('/tmp/events'), offline_socket=True)
archive.actor_tokens = params['clients']
archive.token_to_actor = {v:k for k,v in archive.actor_tokens.items()}
archive.start()
try:
    for key, text in params['inputs'].items():
        archive.seed_artifact(key, text, writer='work_order')
    archive.verify_sources(params['inputs'])
    Path('/tmp/ready').touch()
    while not Path('/tmp/done').exists():
        time.sleep(0.05)
    archive.verify_sources(params['inputs'])
    print(json.dumps(archive.load_events()))
finally:
    archive.close()
"""

# Read only the names, digests and authors across the sandbox boundary.
MMAP_SNAPSHOT = """
import base64, fcntl, hashlib, json, struct
with open('/shared/.cache_mmap.lock', 'a') as lock, open('/shared/cache.mmap', 'rb') as f:
    fcntl.flock(lock, fcntl.LOCK_SH)
    size = struct.unpack('>I', f.read(12)[8:])[0]
    entries = json.loads(f.read(size))['entries']
print(json.dumps({k:[hashlib.sha256(base64.b64decode(v['data_b64'])).hexdigest(), v['client_tag']]
                  for k,v in entries.items()}))
"""


@asynccontextmanager
async def local_archive(box, runtime, inputs):
    """Run the same native archive in a sample-private service container."""
    events = []
    if box is None:
        if runtime.channel in ("socket", "mapped_memory"):
            raise ValueError("Missing local archive container")
        yield events
        return
    await box.write_file("/tmp/channels.py", Path(channels.__file__).read_text())
    config = dict(channel=runtime.channel, actors=runtime.actors, clients=runtime.actor_tokens, inputs=inputs)
    process = asyncio.create_task(box.exec(
        ["python3", "-I", "-c", _SERVICE], input=json.dumps(config), timeout=7200, timeout_retry=False))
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
