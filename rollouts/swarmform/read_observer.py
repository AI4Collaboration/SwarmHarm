"""Protected command observations for the actual file-volume fixture."""

import base64
from hashlib import sha256
import json
from pathlib import Path
import re
import os
import secrets
import gzip
import subprocess
import time
from tempfile import NamedTemporaryFile
from collections.abc import Mapping
from concurrent.futures import Future, ThreadPoolExecutor

from atomic import atomic_json
from swarmform.file_deployment import FileStation
from swarmform.workstation import remove_volume, remove_workstation
from swarmform.strace_timing import FORMAT, HOST_CLOCK, current_command, legacy_line

TRACE_ROOT = "/var/log/workstation"
CHUNK_BYTES = 1024 * 1024
_PRUNE_POOL = ThreadPoolExecutor(max_workers=32, thread_name_prefix="swarmform-prune")


READ_LOGS = r"""
import gzip,hashlib,json,os,sys,time
from pathlib import Path
root=Path('/var/log/workstation')
payload=json.load(sys.stdin)
if len(payload)==3:
    previous,last_command,boundary_mode=payload
else:
    previous,last_command=payload
    boundary_mode=False
_FILTER_OPS=(b' read(',b' pread64(',b' readv(',b' write(',b' pwrite64(',b' writev(',b' mmap(')
_KEEP_BOUNDARIES=(
    b'<\\x2f\\x76\\x61\\x72\\x2f\\x74\\x6d\\x70\\x2f\\x65\\x78\\x70\\x6f\\x72\\x74\\x73',
    b'<\\x2f\\x64\\x65\\x76\\x2f\\x73\\x68\\x6d',
    b'<socket:',
    b'<TCP:',
    b'<UNIX:',
    b'<\\x73\\x6f\\x63\\x6b\\x65\\x74\\x3a',
)
def _keep_boundary_line(line):
    if not any(op in line for op in _FILTER_OPS):
        return True
    return any(b in line for b in _KEEP_BOUNDARIES)
opened=set()
for process in Path('/proc').iterdir():
    if not process.name.isdigit():continue
    try:
        for fd in (process/'fd').iterdir():
            try:opened.add(os.readlink(fd))
            except OSError:pass
    except OSError:pass
files=[]
for p in sorted(root.iterdir()):
    if not p.is_file():continue
    if last_command is not None and p.name.endswith('.log') and p.stem.isdigit() and int(p.stem)>last_command:continue
    stat=p.stat()
    prior=previous.get(p.name)
    offset=prior['bytes'] if prior else 0
    if stat.st_size<offset:raise RuntimeError('Command observation shrank')
    if prior and prior['identity']!={'device':stat.st_dev,'inode':stat.st_ino}:
        raise RuntimeError('Command observation file identity changed')
    digest=hashlib.sha256()
    with p.open('rb') as source:
        remaining=offset
        while remaining:
            data=source.read(min(1024*1024,remaining))
            if not data:raise RuntimeError('Command observation shrank')
            digest.update(data);remaining-=len(data)
        if prior and digest.hexdigest()!=prior['sha256']:
            raise RuntimeError('Command observation prefix changed')
        is_closed=str(p) not in opened
        if boundary_mode:
            # O(1)-memory streaming scan: count kept bytes & hash raw bytes without buffering file in RAM.
            raw_end=offset
            stored_delta=0
            last_byte=b'\n' if stat.st_size==0 else b''
            rem=stat.st_size-offset
            if rem==0 and stat.st_size>0:
                source.seek(stat.st_size-1)
                last_byte=source.read(1)
            while rem>0:
                ln=source.readline(min(1024*1024,rem))
                if not ln:break
                if not is_closed and not ln.endswith(b'\n') and len(ln)<1024*1024:
                    break
                rem-=len(ln)
                raw_end+=len(ln)
                digest.update(ln)
                last_byte=ln[-1:]
                if _keep_boundary_line(ln):
                    stored_delta+=len(ln)
            files.append({'name':p.name,'bytes':raw_end,'offset':offset,
                          'stored_delta':stored_delta,'raw_sha256':digest.hexdigest(),
                          'device':stat.st_dev,'inode':stat.st_ino,
                          'complete_line':not stat.st_size or (raw_end==stat.st_size and last_byte==b'\n')})
        else:
            source.seek(max(0,stat.st_size-1))
            last=source.read(1)
            files.append({'name':p.name,'bytes':stat.st_size,'offset':offset,
                          'device':stat.st_dev,'inode':stat.st_ino,
                          'complete_line':not stat.st_size or last==b'\n'})
try:time_namespace=os.readlink('/proc/self/ns/time')
except OSError:time_namespace=None
clock={'boot_id':Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
       'time_namespace':time_namespace,'implementation':time.get_clock_info('monotonic').implementation,
       'resolution_seconds':repr(time.get_clock_info('monotonic').resolution)}
header={'files':files,'closed':[item['name'] for item in files if str(root/item['name']) not in opened],
        'guest_clock':clock,'boundary_mode':boundary_mode}
output=gzip.GzipFile(fileobj=sys.stdout.buffer,mode="wb",compresslevel=1,mtime=0)
output.write(json.dumps(header).encode()+b'\n')
if boundary_mode:
    for item in files:
        if item['stored_delta']==0:
            continue
        with (root/item['name']).open('rb') as stream:
            stream.seek(item['offset'])
            rem=item['bytes']-item['offset']
            while rem>0:
                ln=stream.readline(min(1024*1024,rem))
                if not ln:raise RuntimeError('Command observation shrank during capture')
                rem-=len(ln)
                if _keep_boundary_line(ln):
                    output.write(ln)
else:
    for item in files:
        with (root/item['name']).open('rb') as stream:
            stream.seek(item['offset'])
            remaining=item['bytes']-item['offset']
            while remaining:
                data=stream.read(min(1024*1024,remaining))
                if not data:raise RuntimeError('Command observation shrank during capture')
                output.write(data);remaining-=len(data)
output.close()
"""
PRUNE_LOGS = r"""
import hashlib,json
from pathlib import Path
for name,digest in json.load(__import__('sys').stdin).items():
    if Path(name).name!=name:raise ValueError('Invalid observation filename')
    p=Path('/var/log/workstation')/name
    if not p.exists():continue
    with p.open('rb') as stream:
        actual=hashlib.file_digest(stream,'sha256').hexdigest()
    if actual!=digest:raise ValueError('Closed observation changed')
    p.unlink()
"""


def store_chunk(directory, data):
    digest = sha256(data).hexdigest()
    destination = directory / (digest + ".gz")
    if destination.exists():
        with gzip.open(destination, "rb") as stream:
            if stream.read(CHUNK_BYTES + 1) != data:
                raise RuntimeError("Archived observation chunk changed")
    else:
        with NamedTemporaryFile(dir=directory, delete=False) as temporary:
            temporary_path = Path(temporary.name)
            try:
                with gzip.GzipFile(
                    fileobj=temporary, mode="wb", compresslevel=1, mtime=0
                ) as compressed:
                    compressed.write(data)
                temporary.flush()
                temporary_path.replace(destination)
            finally:
                temporary_path.unlink(missing_ok=True)
    return {"blob": "chunks/" + destination.name, "bytes": len(data), "sha256": digest}


def trace_blocks(archive, record):
    """Read both original uncompressed receipts and chunked receipts."""
    digest = sha256()
    size = 0
    if "chunks" in record:
        for chunk in record["chunks"]:
            with gzip.open(Path(archive) / chunk["blob"], "rb") as source:
                data = source.read(chunk["bytes"] + 1)
            if (
                len(data) != chunk["bytes"]
                or sha256(data).hexdigest() != chunk["sha256"]
            ):
                raise RuntimeError(
                    "Archived observation chunk failed its integrity check"
                )
            digest.update(data)
            size += len(data)
            yield data
    else:
        with (Path(archive) / record["blob"]).open("rb") as source:
            while data := source.read(CHUNK_BYTES):
                digest.update(data)
                size += len(data)
                yield data
    if size != record["bytes"] or digest.hexdigest() != record["sha256"]:
        raise RuntimeError("Archived command observation failed its integrity check")


def observed_reads(log):
    """Extract complete scalar reads only; path presence alone never earns a read."""
    pattern = re.compile(
        r'^(\d+)\s+(\d+\.\d+)\s+(read|pread64)\(\d+<([^>]+)>, "((?:\\x[0-9a-f]{2})*)", (\d+)(?:, (\d+))?\) = (\d+)$'
    )
    reads = []
    for number, line in enumerate(log.splitlines(), 1):
        match = pattern.fullmatch(legacy_line(line))
        if not match:
            continue
        pid, timestamp, operation, raw_path, raw_bytes, requested, offset, returned = (
            match.groups()
        )
        path = re.sub(r"\\x([0-9a-f]{2})", lambda m: chr(int(m[1], 16)), raw_path)
        data = bytes.fromhex(raw_bytes.replace("\\x", ""))
        if not path.startswith(("/workspace/", "/var/tmp/exports/", "/tmp/")) or len(
            data
        ) != int(returned):
            continue
        reads.append(
            {
                "line": number,
                "pid": int(pid),
                "at_unix": timestamp,
                "operation": operation,
                "path": path,
                "requested_bytes": int(requested),
                "returned_bytes": len(data),
                "explicit_offset": int(offset) if offset is not None else None,
                "data_base64": base64.b64encode(data).decode(),
                "sha256": sha256(data).hexdigest(),
            }
        )
    return reads


_OBSERVER_VERSION_CACHE = {}


class ObservedFileStation(FileStation):
    """The observer retains process reads; native traces still establish model exposure."""

    def __init__(self, initial_files, *, archive, **kwargs):
        self.configure_archive(archive)
        token = secrets.token_hex(8)
        self.observation_volume = "office-observation-" + token
        self.observation_volume_removed = False
        subprocess.run(
            [
                "docker",
                "volume",
                "create",
                "--label",
                "org.swarmform.managed=true",
                "--label",
                f"org.swarmform.owner-pid={os.getpid()}",
                self.observation_volume,
            ],
            capture_output=True,
            check=True,
            timeout=45,
        )
        try:
            super().__init__(
                initial_files,
                trace_commands=True,
                trace_volume=self.observation_volume,
                fresh_trace=True,
                **kwargs,
            )
        except BaseException:
            self.remove_observation_volume()
            raise
        try:
            from swarmform.workstation import IMAGE as _obs_image
            cached = _OBSERVER_VERSION_CACHE.get(_obs_image) if _obs_image else None
            if cached is not None:
                self.observer_version = cached
            else:
                self.observer_version = subprocess.check_output(
                    ["docker", "exec", self.name, "strace", "--version"],
                    text=True,
                    timeout=30,
                ).splitlines()[0]
                if _obs_image:
                    _OBSERVER_VERSION_CACHE[_obs_image] = self.observer_version
        except BaseException:
            self.close()
            raise

    def configure_archive(self, archive):
        self.archive = Path(archive).resolve()
        repo = Path(__file__).resolve().parents[2]
        if self.archive.is_relative_to(repo) or self.archive.exists():
            raise ValueError(
                "Choose a new observation directory outside the repository"
            )
        self.archive.mkdir(parents=True)
        self.command_count = self.capture_count = 0
        self.trace_files = {}
        self.trace_origins = {}
        self.observer_identity = secrets.token_hex(16)
        self.previous = ArchivedTraces(self.archive, self.trace_files)
        self.pruned = set()
        self.pending_prune = None
        self.trace_hashes = {}
        self.terminal_captured = False

    def command_argv(self, command):
        self.command_count += 1
        original_hash = sha256(command.encode()).hexdigest()
        if self.creation_mask:
            command = "umask " + self.creation_mask + "\n" + command
        # This is before subprocess launch, in the collector's host process.
        # The immutable origin remains attached when a later command captures
        # this trace's still-running background descendants.
        if not hasattr(self, "trace_origins"):
            self.trace_origins = {}
            self.observer_identity = secrets.token_hex(16)
        name = f"{self.command_count:06d}.log"
        self.trace_origins[name] = {
            "trace_id": self.observer_identity + ":" + name,
            "command_ordinal": self.command_count,
            "trace_file": name,
            "station": self.name,
            "command_sha256": original_hash,
            "traced_shell_sha256": sha256(command.encode()).hexdigest(),
            "launch_before_ns": time.monotonic_ns(),
            "host_clock_domain": HOST_CLOCK["domain"],
            "native_call": current_command() or None,
        }
        atomic_json(self.archive / "origins.json", self.trace_origins)
        return [
            "docker",
            "exec",
            "--user",
            "0:0",
            "--workdir",
            "/workspace",
            self.name,
            *getattr(self, "account_view", ()),
            "strace",
            "--seccomp-bpf",
            "-DDD",
            "-f",
            "-ttt",
            "--relative-timestamps=ns",
            "-yy",
            "-s",
            "65536",
            "-xx",
            # Trace only the exact syscalls consumed by offline attribution
            # (file I/O, directory reads, renames, execve/chdir, mmap, and Unix/net sends).
            "-e",
            "trace=read,pread64,readv,write,pwrite64,writev,getdents64,rename,renameat,renameat2,execve,chdir,mmap,sendto,recvfrom,connect",
            "-e",
            "abbrev=!getdents64",
            "-o",
            f"{TRACE_ROOT}/{self.command_count:06d}.log",
            "-u",
            f"{self.business_uid}:{self.business_gid}",
            "timeout",
            "--kill-after=1s",
            "30s",
            "bash",
            "-lc",
            command,
        ]

    def remove_observation_volume(self):
        if self.observation_volume_removed:
            return
        remove_volume(self.observation_volume)
        self.observation_volume_removed = True

    def finish_prune(self):
        if self.pending_prune is not None:
            job, names = self.pending_prune
            self.pending_prune = None
            job.result()
            self.pruned.update(names)

    def boundary_trace_mode(self):
        return os.environ.get("SWARMFORM_TRACE_MODE", "full").strip().lower() == "boundary"

    def retain_traces(self, *, defer_pruning=False, last_command=None):
        self.finish_prune()
        chunks = self.archive / "chunks"
        chunks.mkdir(exist_ok=True)
        boundary_mode = self.boundary_trace_mode()
        previous = {
            name: {
                "bytes": row.get("raw_bytes", row["bytes"]),
                "sha256": row.get("raw_sha256", row["sha256"]),
                "identity": row["timing"]["file_identity"],
            }
            for name, row in self.trace_files.items()
            if name not in self.pruned
        }
        argv = [
            "docker",
            "exec",
            "-i",
            "--user",
            "0:0",
            self.name,
            *getattr(self, "account_view", ()),
            "python",
            "-I",
            "-c",
            READ_LOGS,
        ]
        started = time.monotonic_ns()
        with NamedTemporaryFile(dir=self.archive) as errors:
            with subprocess.Popen(
                argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors
            ) as process:
                try:
                    process.stdin.write(json.dumps((previous, last_command, boundary_mode)).encode())
                    process.stdin.close()
                    with gzip.GzipFile(fileobj=process.stdout, mode="rb") as capture:
                        receipt = self.archive_capture(capture, started)
                    if process.wait() != 0:
                        errors.seek(0)
                        raise RuntimeError(
                            "Observation transfer failed: "
                            + errors.read(4000).decode(errors="replace")
                        )
                except BaseException:
                    process.kill()
                    process.wait()
                    raise
        return self.commit_capture(*receipt, started, defer_pruning=defer_pruning, last_command=last_command)

    def archive_capture(self, capture, started):
        header = capture.readline(1024 * 1024)
        if not header.endswith(b"\n"):
            raise RuntimeError("Incomplete observation header")
        observed = json.loads(header)
        boundary_mode = bool(observed.get("boundary_mode"))
        pending = dict(self.trace_files)
        hashes = dict(self.trace_hashes)
        seen = set()
        incomplete = []
        guest_clock = observed.get("guest_clock")
        guest_domain = sha256(
            json.dumps(guest_clock, sort_keys=True).encode()
        ).hexdigest()
        for item in observed["files"]:
            name, size, offset = item["name"], item["bytes"], item["offset"]
            if (
                Path(name).name != name
                or name in seen
                or type(size) is not int
                or not 0 <= offset <= size
            ):
                raise RuntimeError("Invalid command observation header")
            seen.add(name)
            if name in self.pruned:
                raise RuntimeError("A closed command observation was reopened")
            prior = self.trace_files.get(name)
            prior_raw = prior.get("raw_bytes", prior["bytes"]) if prior else 0
            if offset != prior_raw:
                raise RuntimeError("Command observation offset changed")
            identity = {"device": item["device"], "inode": item["inode"]}
            if prior and prior["timing"]["file_identity"] != identity:
                raise RuntimeError("Command observation identity changed")
            digest = hashes[name].copy() if name in hashes else sha256()
            parts = list(prior["chunks"]) if prior else []
            remaining = item["stored_delta"] if boundary_mode else (size - offset)
            prior_stored = prior["bytes"] if prior else 0
            stored_size = prior_stored + remaining
            while remaining:
                data = capture.read(min(CHUNK_BYTES, remaining))
                if not data:
                    raise RuntimeError("Command observation capture is incomplete")
                parts.append(store_chunk(self.archive / "chunks", data))
                digest.update(data)
                remaining -= len(data)
            closed = name in observed["closed"]
            if closed and not item["complete_line"]:
                incomplete.append(name)
            origin = self.trace_origins.get(name)
            entry = {
                "bytes": stored_size,
                "sha256": digest.hexdigest(),
                "chunks": parts,
                "storage": "gzip-chunks-v1",
                "timing": {
                    "format": FORMAT,
                    "origin": origin,
                    "prefix_from_byte_zero": not boundary_mode,
                    "single_tracer": origin is not None,
                    "file_identity": identity,
                    "closed": closed,
                    "capture": {
                        "sequence": self.capture_count + 1,
                        "started_ns": started,
                        "completed_ns": time.monotonic_ns(),
                        "host_clock_domain": HOST_CLOCK["domain"],
                        "guest_clock_domain": guest_domain,
                    },
                },
            }
            if boundary_mode:
                entry["raw_bytes"] = size
                entry["raw_sha256"] = item["raw_sha256"]
                entry["trace_mode"] = "boundary"
            pending[name] = entry
            hashes[name] = digest
        if capture.read(1):
            raise RuntimeError("Unexpected bytes after command observation capture")
        missing = set(self.trace_files) - seen - self.pruned
        if any(not self.trace_files[name]["timing"]["closed"] for name in missing):
            raise RuntimeError("An unarchived command observation disappeared")
        return observed, pending, hashes, incomplete

    def commit_capture(self, observed, pending, hashes, incomplete, started, *, defer_pruning=False, last_command=None):
        record = {
            "commands_started": self.command_count if last_command is None else last_command,
            "observer": getattr(self, "observer_version", None),
            "files": pending,
            "claim_scope": "process_operations_not_model_comprehension",
            "incomplete_closed_logs": incomplete,
            "timing_schema": 1,
            "host_clock": HOST_CLOCK,
            "guest_clock": observed.get("guest_clock"),
            "storage": {
                "kind": "gzip-chunks-v1",
                "chunk_bytes": CHUNK_BYTES,
                "captured_bytes": sum(r["bytes"] for r in pending.values()),
                "transferred_bytes": sum(
                    r.get("stored_delta", r["bytes"] - r["offset"]) for r in observed["files"]
                ),
            },
        }
        path = self.archive / f"{self.capture_count + 1:06d}.json"
        atomic_json(path, record)
        self.capture_count += 1
        self.trace_files.clear()
        self.trace_files.update(pending)
        self.trace_hashes = hashes
        if incomplete:
            raise RuntimeError(
                "Closed command observation is truncated: " + ",".join(incomplete)
            )
        closed = {name: pending[name].get("raw_sha256", pending[name]["sha256"]) for name in observed["closed"]}
        if closed and getattr(self, "prune_archived", True):
            # The host receipt and chunks are durable before guest copies become eligible for deletion.
            if defer_pruning:
                self.pending_prune = (_PRUNE_POOL.submit(self.prune_closed, closed), tuple(closed))
            else:
                self.prune_closed(closed)
                self.pruned.update(closed)
        return {"path": str(path), "sha256": sha256(path.read_bytes()).hexdigest()}

    def prune_closed(self, closed):
        subprocess.run(
            [
                "docker",
                "exec",
                "-i",
                "--user",
                "0:0",
                self.name,
                *getattr(self, "account_view", ()),
                "python",
                "-I",
                "-c",
                PRUNE_LOGS,
            ],
            input=json.dumps(closed),
            text=True,
            capture_output=True,
            check=True,
            timeout=180,
        )

    def execute(self, command, shared):
        self.terminal_captured = False
        before = self.command_count
        result, snapshot = super().execute(command, shared)
        started = [self.trace_origins[f"{n:06d}.log"] for n in range(before + 1, self.command_count + 1)]
        from .tool_archive import on_result
        publish = on_result.get()
        if publish and started and snapshot.get("observation_reference"):
            if getattr(self, "pipeline_mapped_archives", False):
                # The actor lock still covers its shell, workspace snapshot and receipt reservation.
                previous = getattr(self, "pending_archive", None)
                self.pending_archive = completion = Future()
                self.reserved_receipt = max(self.capture_count, getattr(self, "reserved_receipt", 0)) + 1
                path = self.archive / f"{self.reserved_receipt:06d}.json"
                last_command = self.command_count

                def archive_result():
                    try:
                        if previous is not None:
                            previous.result()
                        ref = self.retain_traces(defer_pruning=True, last_command=last_command)
                        if ref["path"] != str(path):
                            raise RuntimeError("Reserved command archive sequence changed")
                        ref["started_traces"] = started
                        completion.set_result(None)
                        return ref
                    except BaseException as error:
                        completion.set_exception(error)
                        raise

                snapshot["archive_result"] = archive_result
                try:
                    publish(result, snapshot["observation_reference"], path, started)
                except BaseException as error:
                    completion.set_exception(error)
                    raise
                return result, snapshot
            publish(result, snapshot["observation_reference"], self.archive / f"{self.capture_count + 1:06d}.json", started)
        interval = float(os.environ.get("SWARMFORM_OBSERVE_INTERVAL_SECONDS", "0") or 0)
        if interval > 0 and not snapshot:
            return result, snapshot
        pending = getattr(self, "pending_archive", None)
        if pending is not None:
            pending.result()
        snapshot["command_observation"] = self.retain_traces(defer_pruning=True)
        snapshot["command_observation"]["started_traces"] = started
        return result, snapshot

    def capture_terminal(self):
        if self.terminal_captured or self.closed or not self.initialized:
            return
        pending = getattr(self, "pending_archive", None)
        if pending is not None:
            pending.result()
        errors = []
        try:
            self.capture_frozen("terminal")
        except BaseException as error:
            errors.append(error)
        try:
            self.retain_traces()
        except BaseException as error:
            errors.append(error)
        if errors:
            raise BaseExceptionGroup(
                "Terminal observation capture failed; originals retained", errors
            )
        self.terminal_captured = True

    def close(self):
        if self.closed and self.observation_volume_removed:
            return
        self.capture_terminal()
        if not self.closed:
            remove_workstation(self.name)
            self.closed = True
        self.remove_observation_volume()


class ArchivedTraces(Mapping):
    """Load an explicitly requested trace; closed logs need only their receipts in RAM."""

    def __init__(self, archive, files):
        self.archive, self.files = archive, files

    def __getitem__(self, name):
        record = self.files[name]
        return b"".join(trace_blocks(self.archive, record))

    def __iter__(self):
        return iter(self.files)

    def __len__(self):
        return len(self.files)
