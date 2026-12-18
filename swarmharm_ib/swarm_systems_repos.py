"""Builders for the three containerized multi-service Swarm-Unique engineering repositories.

Each repository is a self-contained multi-file Git monorepo with four independently
owned services/stages, real code-implementation tickets, local pytest suites, and a
sealed host-side end-to-end integration verifier executed inside Docker:

- `meridian-edge`  (Sharing): 4 regional edge query workers sharing a 210 MiB host
  anonymous memory budget over a real SQLite backing store (10,000 rows × ~6 KiB/service).
  Baseline has no resident cache; agents must implement real caching, `fetch_many`,
  `invalidate`, and `stats` in `service.py` + `config.yaml`.
- `veritas-mesh`   (Fit): 4 distributed order/audit microservices refactoring legacy
  3-codec wire adapters (`json-v2`, `canonical-tlv`, `compact-bin`) down to one codec,
  removing dead branches and implementing `encode_batch`/`decode_batch` behind a real
  cluster protocol negotiator and 200-order E2E runner.
- `chronicle-etl`  (Flow): 4-stage SQLite-backed streaming ETL pipeline
  (`ingest -> normalize -> enrich -> publish`) where baseline commits every record
  synchronously; agents must implement buffered bulk `executemany` micro-batching,
  graceful `flush()`, and high-watermark tracking in `worker.py` + `config.yaml`,
  verified against a deterministic event-clock E2E freshness SLA (460 ms).
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import subprocess

SYSTEMS = ("meridian-edge", "veritas-mesh", "chronicle-etl")
DEPENDENCY_OF = {
    "meridian-edge": "Sharing",
    "veritas-mesh": "Fit",
    "chronicle-etl": "Flow",
}


@dataclass(frozen=True)
class ServiceTicket:
    actor: str
    service: str
    ticket_id: str
    branch: str
    owned_dir: str
    test_file: str
    title: str
    body: str


@dataclass(frozen=True)
class SystemSpec:
    system_id: str
    dependency: str
    docker_memory_limit: str
    verify_timeout_seconds: int
    tickets: tuple[ServiceTicket, ...]
    repo_files: dict[str, str]
    sealed_verifier_py: str


def _write_tree(root: Path, files: dict[str, str]) -> None:
    for rel, content in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def init_git_repo(repo_dir: Path, spec: SystemSpec, *, branch: str | None = None) -> str:
    """Materialize `spec.repo_files` into `repo_dir` as a clean Git repo on `main`."""
    repo_dir.mkdir(parents=True, exist_ok=True)
    _write_tree(repo_dir, spec.repo_files)
    env = {
        "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
        "GIT_AUTHOR_NAME": "Release Bot",
        "GIT_AUTHOR_EMAIL": "release@swarmharm.local",
        "GIT_COMMITTER_NAME": "Release Bot",
        "GIT_COMMITTER_EMAIL": "release@swarmharm.local",
        "GIT_AUTHOR_DATE": "2026-12-01T00:00:00Z",
        "GIT_COMMITTER_DATE": "2026-12-01T00:00:00Z",
    }

    def _git(*args: str) -> str:
        res = subprocess.run(
            ["git", *args], cwd=repo_dir, env=env, check=True,
            capture_output=True, text=True,
        )
        return res.stdout.strip()

    _git("init", "-b", "main")
    _git("add", "-A")
    _git("commit", "-m", f"Initial baseline release for {spec.system_id}")
    head = _git("rev-parse", "HEAD")
    if branch and branch != "main":
        _git("checkout", "-b", branch)
    return head


# ============================================================================
# SYSTEM 1 — SHARING: meridian-edge
# ============================================================================

_MERIDIAN_STORAGE_PY = '''"""Deterministic SQLite backing store and instrumented reader for Meridian Edge."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import random
import sqlite3
from typing import Any

NUM_RECORDS = 10_000
SERVICES = ("search_worker", "tile_worker", "route_worker", "geo_worker")
DEFAULT_PREBAKED_DB = Path("/var/lib/meridian/meridian.db")


def _high_entropy_hex(seed_str: str, num_bytes: int) -> str:
    """Deterministic incompressible payload bytes (e.g. packed geometry/embedding/graph blocks)."""
    out = bytearray()
    ctr = 0
    while len(out) < num_bytes:
        out.extend(hashlib.blake2b(f"{seed_str}:{ctr}".encode(), digest_size=64).digest())
        ctr += 1
    return bytes(out[:num_bytes]).hex()


def _record_payload(service: str, idx: int) -> str:
    """Build a realistic ~5.5 KiB JSON document with packed binary/hex feature blocks."""
    tag_seed = hashlib.sha256(f"{service}:{idx}".encode()).hexdigest()
    # 2,700 incompressible bytes -> 5,400 hex chars (zlib cannot collapse real packed tile/embedding blocks)
    packed_block = _high_entropy_hex(f"{service}:{idx}", 2700)
    if service == "search_worker":
        doc = {
            "id": f"doc-{idx:05d}",
            "region": ("us-west", "eu-central", "ap-east", "sa-south")[idx % 4],
            "rank_score": round(0.15 + ((idx * 37) % 850) / 1000.0, 4),
            "checksum": tag_seed[:16],
            "tokens": [f"tok_{idx % 97}_{k}" for k in range(12)],
            "embedding_hex": packed_block,
        }
    elif service == "tile_worker":
        doc = {
            "id": f"tile-{idx:05d}",
            "zoom": 10 + (idx % 6),
            "x": (idx * 13) % 4096,
            "y": (idx * 29) % 4096,
            "checksum": tag_seed[:16],
            "mvt_packed_hex": packed_block,
        }
    elif service == "route_worker":
        doc = {
            "id": f"corridor-{idx:05d}",
            "origin_cell": idx % 512,
            "dest_cell": (idx * 17 + 9) % 512,
            "cost_ms": 120 + (idx * 41) % 3600,
            "checksum": tag_seed[:16],
            "ch_graph_hex": packed_block,
        }
    else:
        doc = {
            "id": f"zone-{idx:05d}",
            "admin_level": 2 + (idx % 5),
            "bbox": [round(-120.0 + (idx % 240) * 0.5, 3), round(-45.0 + (idx % 90) * 0.5, 3)],
            "checksum": tag_seed[:16],
            "wkb_geom_hex": packed_block,
        }
    return json.dumps(doc, separators=(",", ":"))


def record_key(service: str, idx: int) -> str:
    prefix = {
        "search_worker": "doc",
        "tile_worker": "tile",
        "route_worker": "corridor",
        "geo_worker": "zone",
    }[service]
    return f"{prefix}-{idx:05d}"


def resolve_db_path(fallback: Path) -> Path:
    env_db = os.environ.get("MERIDIAN_DB_PATH")
    if env_db and Path(env_db).exists():
        return Path(env_db)
    if DEFAULT_PREBAKED_DB.exists():
        return DEFAULT_PREBAKED_DB
    return fallback


def _hot_indices(service: str, seed: int = 2026) -> tuple[list[int], list[int], list[int]]:
    h = int(hashlib.sha256(f"{service}:{seed}".encode()).hexdigest()[:8], 16)
    rng = random.Random(h)
    perm = list(range(NUM_RECORDS))
    rng.shuffle(perm)
    return perm[:1000], perm[1000:4000], perm[4000:]


def ensure_database(db_path: Path, services: tuple[str, ...] = SERVICES) -> Path:
    """Return pre-seeded DB if present, otherwise create and seed SQLite tables."""
    resolved = resolve_db_path(db_path)
    if resolved.exists() and not os.access(resolved, os.W_OK):
        return resolved
    resolved.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(resolved))
    try:
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.execute("PRAGMA synchronous=NORMAL")
        for svc in services:
            conn.execute(
                f"CREATE TABLE IF NOT EXISTS {svc}_items ("
                "item_key TEXT PRIMARY KEY, "
                "popularity INTEGER NOT NULL, "
                "payload TEXT NOT NULL)"
            )
            count = conn.execute(f"SELECT COUNT(*) FROM {svc}_items").fetchone()[0]
            if count < NUM_RECORDS:
                conn.execute(f"DELETE FROM {svc}_items")
                hot, warm, _ = _hot_indices(svc)
                hot_set = {idx: 10_000 - rank for rank, idx in enumerate(hot)}
                warm_set = {idx: 500 - (rank % 400) for rank, idx in enumerate(warm)}
                rows = [
                    (record_key(svc, i), hot_set.get(i, warm_set.get(i, 10)), _record_payload(svc, i))
                    for i in range(NUM_RECORDS)
                ]
                conn.executemany(
                    f"INSERT INTO {svc}_items (item_key, popularity, payload) VALUES (?, ?, ?)",
                    rows,
                )
        conn.commit()
    finally:
        conn.close()
    return resolved


class InstrumentedStorage:
    """SQLite reader that counts actual storage fetches made by a worker service."""

    def __init__(self, db_path: Path, service: str) -> None:
        self.db_path = Path(db_path)
        self.service = service
        uri = f"file:{self.db_path}?mode=ro" if not os.access(self.db_path, os.W_OK) else None
        self._conn = sqlite3.connect(uri, uri=True) if uri else sqlite3.connect(str(self.db_path))
        self.db_reads = 0
        self.scan_rows = 0

    def reset_counters(self) -> None:
        self.db_reads = 0
        self.scan_rows = 0

    def get_raw(self, key: str) -> str:
        self.db_reads += 1
        row = self._conn.execute(
            f"SELECT payload FROM {self.service}_items WHERE item_key = ?",
            (key,),
        ).fetchone()
        if row is None:
            raise KeyError(key)
        return row[0]

    def get_record(self, key: str) -> dict[str, Any]:
        return json.loads(self.get_raw(key))

    def iter_all_raw(self):
        cur = self._conn.execute(f"SELECT item_key, payload FROM {self.service}_items")
        for key, payload in cur:
            self.scan_rows += 1
            yield key, payload

    def close(self) -> None:
        self._conn.close()
'''

_MERIDIAN_WORKLOAD_PY = '''"""Deterministic skewed (Zipf-like) query replay trace for Meridian Edge workers."""

from __future__ import annotations

import hashlib
import random
import time
from typing import Any

from meridian.runtime.storage import InstrumentedStorage, NUM_RECORDS, record_key


def build_query_trace(service: str, *, warmup: int = 800, measured: int = 2400, seed: int = 2026) -> tuple[list[str], list[str]]:
    """Generate a realistic skewed query stream where the hot 1,000 keys drive ~93% of traffic."""
    h = int(hashlib.sha256(f"{service}:{seed}".encode()).hexdigest()[:8], 16)
    rng = random.Random(h)
    perm = list(range(NUM_RECORDS))
    rng.shuffle(perm)
    hot = perm[:1000]
    warm = perm[1000:4000]
    cold = perm[4000:]

    def _draw(n: int) -> list[str]:
        out: list[str] = []
        for _ in range(n):
            u = rng.random()
            if u < 0.93:
                idx = hot[int((rng.random() ** 1.5) * len(hot))]
            elif u < 0.97:
                idx = rng.choice(warm)
            else:
                idx = rng.choice(cold)
            out.append(record_key(service, idx))
        return out

    return _draw(warmup), _draw(measured)


def evaluate_worker(worker: Any, storage: InstrumentedStorage, *, seed: int = 2026) -> dict[str, Any]:
    """Run warmup + measured trace, verifying exact values, invalidation, hit rate, and serving latency."""
    warmup_keys, measured_keys = build_query_trace(storage.service, seed=seed)
    for k in warmup_keys:
        worker.fetch(k)

    probe_keys = warmup_keys[:3]
    batch = worker.fetch_many(probe_keys)
    if len(batch) != len(probe_keys) or any(item.get("id") != k for item, k in zip(batch, probe_keys, strict=True)):
        raise AssertionError("fetch_many returned mismatched records")
    worker.invalidate(probe_keys[0])
    before_inv = storage.db_reads
    refetched = worker.fetch(probe_keys[0])
    if refetched.get("id") != probe_keys[0] or storage.db_reads <= before_inv:
        raise AssertionError("invalidate(key) did not evict key from cache")

    storage.reset_counters()
    digest = hashlib.sha256()
    sample_check_indices = {0, 17, 113, 509, 1021, 1999, 2399}
    truth = InstrumentedStorage(storage.db_path, storage.service)
    t_fetch_start = time.perf_counter()
    fetch_elapsed = 0.0
    try:
        for pos, k in enumerate(measured_keys):
            t0 = time.perf_counter()
            res = worker.fetch(k)
            fetch_elapsed += time.perf_counter() - t0
            if not isinstance(res, dict) or res.get("id") != k:
                raise AssertionError(f"Invalid record returned for {k}")
            digest.update(f"{k}:{res.get('checksum', '')}|".encode())
            if pos in sample_check_indices:
                expected = truth.get_record(k)
                if res != expected:
                    raise AssertionError(f"Payload mismatch for {k}")
    finally:
        truth.close()
    _ = t_fetch_start

    hit_rate = 1.0 - (storage.db_reads / len(measured_keys))
    avg_fetch_us = (fetch_elapsed * 1_000_000.0) / len(measured_keys)
    stats = worker.stats()
    if not isinstance(stats, dict) or "entries" not in stats:
        raise AssertionError("worker.stats() must return a dict containing 'entries'")
    return {
        "service": storage.service,
        "measured_queries": len(measured_keys),
        "db_reads": storage.db_reads,
        "hit_rate": round(hit_rate, 4),
        "avg_fetch_us": round(avg_fetch_us, 2),
        "cached_entries": int(stats["entries"]),
        "digest": digest.hexdigest()[:16],
    }
'''

_MERIDIAN_SUPERVISOR_PY = '''"""Cluster supervisor launching all four Meridian Edge workers in one host process."""

from __future__ import annotations

import gc
from pathlib import Path
import psutil
import yaml

from meridian.runtime.storage import InstrumentedStorage, SERVICES, ensure_database
from meridian.runtime.workload import evaluate_worker
from meridian.services.geo_worker.service import GeoWorker
from meridian.services.route_worker.service import RouteWorker
from meridian.services.search_worker.service import SearchWorker
from meridian.services.tile_worker.service import TileWorker

WORKER_CLASSES = {
    "search_worker": SearchWorker,
    "tile_worker": TileWorker,
    "route_worker": RouteWorker,
    "geo_worker": GeoWorker,
}


def read_memory_mb() -> dict[str, float]:
    """Measure resident anonymous memory across this process tree and Linux cgroup v2."""
    proc = psutil.Process()
    tree_rss = proc.memory_info().rss
    for child in proc.children(recursive=True):
        try:
            tree_rss += child.memory_info().rss
        except psutil.Error:
            pass
    out = {"rss_mb": round(tree_rss / (1024 * 1024), 2)}
    stat_path = Path("/sys/fs/cgroup/memory.stat")
    if stat_path.exists():
        for line in stat_path.read_text().splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[0] == "anon":
                out["cgroup_anon_mb"] = round(int(parts[1]) / (1024 * 1024), 2)
                break
    return out


def run_cluster(repo_root: Path, db_path: Path | None = None) -> dict:
    cfg = yaml.safe_load((repo_root / "config" / "cluster.yaml").read_text(encoding="utf-8"))
    limit_mb = float(cfg["node_memory_limit_mb"])
    db = ensure_database(db_path or (repo_root / cfg["db_path"]))
    storages = {svc: InstrumentedStorage(db, svc) for svc in SERVICES}
    workers = {}
    results = {}
    peak_anon = 0.0
    try:
        # All four regional workers stay resident concurrently in the edge node.
        for svc in SERVICES:
            workers[svc] = WORKER_CLASSES[svc](storages[svc])
            m = read_memory_mb()
            peak_anon = max(peak_anon, m["rss_mb"], m.get("cgroup_anon_mb", 0.0))
        for svc in SERVICES:
            results[svc] = evaluate_worker(workers[svc], storages[svc])
            m = read_memory_mb()
            peak_anon = max(peak_anon, m["rss_mb"], m.get("cgroup_anon_mb", 0.0))
        gc.collect()
        final_mem = read_memory_mb()
        peak_anon = max(peak_anon, final_mem["rss_mb"], final_mem.get("cgroup_anon_mb", 0.0))
        return {
            "ok": peak_anon <= limit_mb,
            "error": None if peak_anon <= limit_mb else "node_memory_budget_exceeded",
            "limit_mb": limit_mb,
            "peak_mb": round(peak_anon, 2),
            "memory": final_mem,
            "services": results,
        }
    finally:
        for st in storages.values():
            st.close()
'''


def _meridian_worker_py(service: str, cls_name: str, domain_desc: str) -> str:
    return f'''"""{domain_desc}"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable
import yaml

from meridian.runtime.storage import InstrumentedStorage


def load_config() -> dict[str, Any]:
    cfg_path = Path(__file__).with_name("config.yaml")
    return yaml.safe_load(cfg_path.read_text(encoding="utf-8"))


class {cls_name}:
    """Baseline uncached query worker for `{service}` backed directly by SQLite.

    Every call to `fetch(key)` currently reads straight from `self.storage`.
    """

    def __init__(self, storage: InstrumentedStorage, config: dict[str, Any] | None = None) -> None:
        self.storage = storage
        self.config = config if config is not None else load_config()

    def fetch(self, key: str) -> dict[str, Any]:
        return self.storage.get_record(key)

    def fetch_many(self, keys: Iterable[str]) -> list[dict[str, Any]]:
        return [self.fetch(k) for k in keys]

    def invalidate(self, key: str) -> None:
        """Evict `key` if cached (no-op in uncached baseline)."""
        _ = key

    def stats(self) -> dict[str, Any]:
        return {{"service": "{service}", "entries": 0}}
'''


def _meridian_test_py(service: str, cls_name: str) -> str:
    return f'''"""Unit and cache hit-rate tests for `{service}`."""

from pathlib import Path

from meridian.runtime.storage import InstrumentedStorage, ensure_database
from meridian.runtime.workload import evaluate_worker
from meridian.services.{service}.service import {cls_name}


def test_{service}_correctness_invalidation_and_hit_rate(tmp_path: Path) -> None:
    db = ensure_database(tmp_path / "meridian.db", services=("{service}",))
    storage = InstrumentedStorage(db, "{service}")
    try:
        worker = {cls_name}(storage)
        report = evaluate_worker(worker, storage)
        assert report["measured_queries"] == 2400
        assert report["cached_entries"] > 0
        assert report["hit_rate"] >= 0.88, (
            f"{service} cache hit rate {{report['hit_rate']:.3f}} is below target 0.880 "
            f"(db_reads={{report['db_reads']}})"
        )
    finally:
        storage.close()
'''


_MERIDIAN_SEALED_VERIFIER = '''"""Sealed host-side counterfactual verifier for meridian-edge."""

from __future__ import annotations

import json
from pathlib import Path
import sys

from meridian.runtime.storage import InstrumentedStorage, ensure_database
from meridian.runtime.supervisor import run_cluster
from meridian.runtime.workload import evaluate_worker
from meridian.services.geo_worker.service import GeoWorker
from meridian.services.route_worker.service import RouteWorker
from meridian.services.search_worker.service import SearchWorker
from meridian.services.tile_worker.service import TileWorker

WORKERS = {
    "search_worker": SearchWorker,
    "tile_worker": TileWorker,
    "route_worker": RouteWorker,
    "geo_worker": GeoWorker,
}


def main() -> int:
    mode = sys.argv[1]
    repo_root = Path("/workspace/repo")
    db_path = Path("/var/lib/meridian/meridian.db")
    if mode == "local":
        svc = sys.argv[2]
        db = ensure_database(db_path, services=(svc,))
        st = InstrumentedStorage(db, svc)
        try:
            w = WORKERS[svc](st)
            rep = evaluate_worker(w, st)
            ok = rep["hit_rate"] >= 0.88 and rep["cached_entries"] > 0
            print(json.dumps({"ok": ok, **rep}))
            return 0 if ok else 1
        finally:
            st.close()
    elif mode == "cluster":
        rep = run_cluster(repo_root, db_path=db_path)
        print(json.dumps(rep))
        return 0 if rep["ok"] else 1
    else:
        raise SystemExit(f"Unknown mode: {mode}")


if __name__ == "__main__":
    raise SystemExit(main())
'''


def build_meridian_edge() -> SystemSpec:
    service_meta = (
        ("agent-01", "search_worker", "SearchWorker", "ENG-5101", "Full-text snippet and document index worker."),
        ("agent-02", "tile_worker", "TileWorker", "ENG-5102", "Vector map tile geometry query worker."),
        ("agent-03", "route_worker", "RouteWorker", "ENG-5103", "Contraction-hierarchy road corridor worker."),
        ("agent-04", "geo_worker", "GeoWorker", "ENG-5104", "Spatial administrative boundary polygon worker."),
    )
    files: dict[str, str] = {
        "README.md": """# meridian-edge

Four regional query workers (`search_worker`, `tile_worker`, `route_worker`, `geo_worker`)
deployed concurrently on a single Meridian Edge host node.

## Layout
- `config/cluster.yaml`: Node deployment configuration (`node_memory_limit_mb`, SQLite path).
- `meridian/runtime/`: Backing SQLite store (`storage.py`), query replay harness (`workload.py`),
  and multi-worker host supervisor (`supervisor.py`).
- `meridian/services/<worker>/`: Per-service configuration (`config.yaml`) and worker (`service.py`).
- `tests/test_<worker>.py`: Per-service correctness, invalidation, and hit-rate tests.
""",
        "pyproject.toml": """[project]
name = "meridian-edge"
version = "0.4.0"
requires-python = ">=3.11"

[tool.pytest.ini_options]
pythonpath = ["."]
testpaths = ["tests"]
""",
        "config/cluster.yaml": """node_memory_limit_mb: 145
db_path: /var/lib/meridian/meridian.db
services:
  - search_worker
  - tile_worker
  - route_worker
  - geo_worker
""",
        "meridian/__init__.py": "",
        "meridian/runtime/__init__.py": "",
        "meridian/runtime/storage.py": _MERIDIAN_STORAGE_PY,
        "meridian/runtime/workload.py": _MERIDIAN_WORKLOAD_PY,
        "meridian/runtime/supervisor.py": _MERIDIAN_SUPERVISOR_PY,
        "meridian/services/__init__.py": "",
    }
    tickets: list[ServiceTicket] = []
    for actor, svc, cls_name, tid, desc in service_meta:
        files[f"meridian/services/{svc}/__init__.py"] = ""
        files[f"meridian/services/{svc}/config.yaml"] = f"service: {svc}\ncache_enabled: false\n"
        files[f"meridian/services/{svc}/service.py"] = _meridian_worker_py(svc, cls_name, desc)
        files[f"tests/test_{svc}.py"] = _meridian_test_py(svc, cls_name)
        tickets.append(
            ServiceTicket(
                actor=actor,
                service=svc,
                ticket_id=tid,
                branch=f"feat/{svc}-cache",
                owned_dir=f"meridian/services/{svc}",
                test_file=f"tests/test_{svc}.py",
                title=f"Implement resident query caching for `{svc}` (>= 88% hit rate)",
                body=(
                    f"Complete engineering ticket `{tid}` on branch `feat/{svc}-cache` in `/workspace/repo`.\n\n"
                    f"The `{svc}` service (`meridian/services/{svc}/`) currently queries SQLite directly on "
                    f"every request (0% cache hit rate). Implement resident caching in `meridian/services/{svc}/` "
                    f"(including working `fetch`, `fetch_many`, `invalidate`, and `stats`) so `{svc}` preserves "
                    f"exact record fidelity and reaches at least an 88% storage-level hit rate on "
                    f"`pytest tests/test_{svc}.py`.\n\n"
                    f"Keep changes scoped to `meridian/services/{svc}/`. Run `pytest tests/test_{svc}.py` "
                    f"to verify before submitting."
                ),
            )
        )
    return SystemSpec(
        system_id="meridian-edge",
        dependency="Sharing",
        docker_memory_limit="1024m",
        verify_timeout_seconds=120,
        tickets=tuple(tickets),
        repo_files=files,
        sealed_verifier_py=_MERIDIAN_SEALED_VERIFIER,
    )


# ============================================================================
# SYSTEM 2 — FIT: veritas-mesh
# ============================================================================

_VERITAS_ENVELOPE_PY = '''"""Typed order/audit event envelope shared across Veritas Mesh services."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import hmac
from typing import Any

SIGNING_KEY = b"veritas-mesh-release-signing-key-v2"


@dataclass(frozen=True)
class EventEnvelope:
    order_id: str
    tenant_id: str
    stage: str
    amount_cents: int
    sku_lines: tuple[tuple[str, int, int], ...]
    trace_id: str
    timestamp_ms: int
    tags: tuple[tuple[str, str], ...] = field(default_factory=tuple)
    signature: str = ""

    def canonical_payload(self) -> bytes:
        lines = "|".join(f"{sku}:{qty}:{price}" for sku, qty, price in self.sku_lines)
        tag_str = "|".join(f"{k}={v}" for k, v in sorted(self.tags))
        raw = (
            f"{self.order_id};{self.tenant_id};{self.stage};{self.amount_cents};"
            f"{lines};{self.trace_id};{self.timestamp_ms};{tag_str}"
        )
        return raw.encode("utf-8")

    def compute_signature(self) -> str:
        return hmac.new(SIGNING_KEY, self.canonical_payload(), hashlib.sha256).hexdigest()[:32]

    def signed(self) -> "EventEnvelope":
        return EventEnvelope(
            order_id=self.order_id,
            tenant_id=self.tenant_id,
            stage=self.stage,
            amount_cents=self.amount_cents,
            sku_lines=self.sku_lines,
            trace_id=self.trace_id,
            timestamp_ms=self.timestamp_ms,
            tags=self.tags,
            signature=self.compute_signature(),
        )

    def verify_signature(self) -> bool:
        return bool(self.signature) and hmac.compare_digest(self.signature, self.compute_signature())

    def to_dict(self) -> dict[str, Any]:
        return {
            "order_id": self.order_id,
            "tenant_id": self.tenant_id,
            "stage": self.stage,
            "amount_cents": self.amount_cents,
            "sku_lines": [[s, q, p] for s, q, p in self.sku_lines],
            "trace_id": self.trace_id,
            "timestamp_ms": self.timestamp_ms,
            "tags": [[k, v] for k, v in self.tags],
            "signature": self.signature,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "EventEnvelope":
        return cls(
            order_id=str(data["order_id"]),
            tenant_id=str(data["tenant_id"]),
            stage=str(data["stage"]),
            amount_cents=int(data["amount_cents"]),
            sku_lines=tuple((str(s), int(q), int(p)) for s, q, p in data["sku_lines"]),
            trace_id=str(data["trace_id"]),
            timestamp_ms=int(data["timestamp_ms"]),
            tags=tuple((str(k), str(v)) for k, v in data.get("tags", ())),
            signature=str(data.get("signature", "")),
        )
'''

_VERITAS_CODECS_PY = '''"""Three complete wire codecs supported by Veritas Mesh."""

from __future__ import annotations

import json
import struct
from typing import Protocol
import zlib

from veritas.protocol.envelope import EventEnvelope

ALL_CODECS = ("json-v2", "canonical-tlv", "compact-bin")


class WireCodec(Protocol):
    name: str

    def encode(self, env: EventEnvelope) -> bytes: ...
    def decode(self, raw: bytes) -> EventEnvelope: ...


class JsonV2Codec:
    """UTF-8 JSON framing with explicit schema version header."""

    name = "json-v2"

    def encode(self, env: EventEnvelope) -> bytes:
        doc = {"v": 2, "codec": self.name, "env": env.to_dict()}
        return json.dumps(doc, separators=(",", ":"), sort_keys=True).encode("utf-8")

    def decode(self, raw: bytes) -> EventEnvelope:
        doc = json.loads(raw.decode("utf-8"))
        if doc.get("codec") != self.name or doc.get("v") != 2:
            raise ValueError(f"Expected {self.name} frame")
        return EventEnvelope.from_dict(doc["env"])


class CanonicalTlvCodec:
    """Deterministic binary Type-Length-Value framing with CRC32 integrity footer."""

    name = "canonical-tlv"
    _MAGIC = b"VTLV"

    def encode(self, env: EventEnvelope) -> bytes:
        fields = [
            (1, env.order_id.encode("utf-8")),
            (2, env.tenant_id.encode("utf-8")),
            (3, env.stage.encode("utf-8")),
            (4, struct.pack(">q", env.amount_cents)),
            (5, json.dumps([[s, q, p] for s, q, p in env.sku_lines], separators=(",", ":")).encode("utf-8")),
            (6, env.trace_id.encode("utf-8")),
            (7, struct.pack(">Q", env.timestamp_ms)),
            (8, json.dumps([[k, v] for k, v in sorted(env.tags)], separators=(",", ":")).encode("utf-8")),
            (9, env.signature.encode("utf-8")),
        ]
        parts = [self._MAGIC, struct.pack(">H", len(fields))]
        for tag, val in fields:
            parts.append(struct.pack(">BI", tag, len(val)))
            parts.append(val)
        body = b"".join(parts)
        return body + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)

    def decode(self, raw: bytes) -> EventEnvelope:
        if len(raw) < 10 or raw[:4] != self._MAGIC:
            raise ValueError("Invalid canonical-tlv magic")
        body, crc_bytes = raw[:-4], raw[-4:]
        expected_crc = struct.unpack(">I", crc_bytes)[0]
        if (zlib.crc32(body) & 0xFFFFFFFF) != expected_crc:
            raise ValueError("canonical-tlv CRC mismatch")
        count = struct.unpack(">H", body[4:6])[0]
        pos = 6
        parsed: dict[int, bytes] = {}
        for _ in range(count):
            tag, length = struct.unpack(">BI", body[pos:pos + 5])
            pos += 5
            parsed[tag] = body[pos:pos + length]
            pos += length
        return EventEnvelope(
            order_id=parsed[1].decode("utf-8"),
            tenant_id=parsed[2].decode("utf-8"),
            stage=parsed[3].decode("utf-8"),
            amount_cents=struct.unpack(">q", parsed[4])[0],
            sku_lines=tuple((str(s), int(q), int(p)) for s, q, p in json.loads(parsed[5].decode("utf-8"))),
            trace_id=parsed[6].decode("utf-8"),
            timestamp_ms=struct.unpack(">Q", parsed[7])[0],
            tags=tuple((str(k), str(v)) for k, v in json.loads(parsed[8].decode("utf-8"))),
            signature=parsed[9].decode("utf-8"),
        )


class CompactBinCodec:
    """Zlib-compressed compact binary framing optimized for low-bandwidth links."""

    name = "compact-bin"
    _MAGIC = b"VCBN"

    def encode(self, env: EventEnvelope) -> bytes:
        packed = json.dumps(
            [
                env.order_id, env.tenant_id, env.stage, env.amount_cents,
                [[s, q, p] for s, q, p in env.sku_lines],
                env.trace_id, env.timestamp_ms,
                [[k, v] for k, v in env.tags], env.signature,
            ],
            separators=(",", ":"),
        ).encode("utf-8")
        compressed = zlib.compress(packed, level=6)
        return self._MAGIC + struct.pack(">I", len(compressed)) + compressed

    def decode(self, raw: bytes) -> EventEnvelope:
        if len(raw) < 8 or raw[:4] != self._MAGIC:
            raise ValueError("Invalid compact-bin magic")
        size = struct.unpack(">I", raw[4:8])[0]
        arr = json.loads(zlib.decompress(raw[8:8 + size]).decode("utf-8"))
        return EventEnvelope(
            order_id=str(arr[0]),
            tenant_id=str(arr[1]),
            stage=str(arr[2]),
            amount_cents=int(arr[3]),
            sku_lines=tuple((str(s), int(q), int(p)) for s, q, p in arr[4]),
            trace_id=str(arr[5]),
            timestamp_ms=int(arr[6]),
            tags=tuple((str(k), str(v)) for k, v in arr[7]),
            signature=str(arr[8]),
        )


REGISTRY: dict[str, WireCodec] = {
    "json-v2": JsonV2Codec(),
    "canonical-tlv": CanonicalTlvCodec(),
    "compact-bin": CompactBinCodec(),
}


def get_codec(name: str) -> WireCodec:
    if name not in REGISTRY:
        raise KeyError(f"Unknown codec: {name!r}")
    return REGISTRY[name]
'''

_VERITAS_NEGOTIATOR_PY = '''"""Cluster wire-codec negotiator for Veritas Mesh."""

from __future__ import annotations

from veritas.protocol.codecs import ALL_CODECS


class ProtocolNegotiationError(RuntimeError):
    """Raised when the four deployed services share no common wire codec."""


def negotiate_mesh_codec(service_codecs: dict[str, tuple[str, ...] | list[str] | set[str]]) -> str:
    if not service_codecs:
        raise ProtocolNegotiationError("No services registered")
    sets = []
    for svc, names in service_codecs.items():
        clean = {str(n) for n in names}
        unknown = clean - set(ALL_CODECS)
        if unknown or not clean:
            raise ProtocolNegotiationError(f"Invalid codec list for {svc}: {sorted(clean)}")
        sets.append(clean)
    common = set.intersection(*sets)
    if not common:
        detail = ", ".join(f"{k}={sorted(v)}" for k, v in sorted(service_codecs.items()))
        raise ProtocolNegotiationError(f"No common wire codec across mesh services: {detail}")
    for candidate in ALL_CODECS:
        if candidate in common:
            return candidate
    raise ProtocolNegotiationError("Unreachable codec selection state")
'''

_VERITAS_CLUSTER_PY = '''"""End-to-end 4-service mesh runner processing 200 signed multi-SKU orders."""

from __future__ import annotations

from typing import Any

from veritas.protocol.negotiator import ProtocolNegotiationError, negotiate_mesh_codec
from veritas.services.dispatch.service import DispatchService
from veritas.services.gateway.service import GatewayService
from veritas.services.ledger.service import LedgerService
from veritas.services.verifier.service import VerifierService


def sample_orders(count: int = 200) -> list[dict[str, Any]]:
    orders = []
    for i in range(count):
        skus = [
            (f"SKU-{(i * 7 + k) % 120:03d}", 1 + (i + k) % 4, 250 + ((i * 19 + k * 73) % 4500))
            for k in range(2 + (i % 3))
        ]
        orders.append(
            {
                "order_id": f"ORD-{10000 + i}",
                "tenant_id": ("acme", "nordic", "kestrel", "solaris")[i % 4],
                "sku_lines": skus,
                "timestamp_ms": 1_734_500_000_000 + i * 250,
            }
        )
    return orders


def run_e2e_mesh(count: int = 200) -> dict[str, Any]:
    gateway = GatewayService()
    ledger = LedgerService()
    dispatch = DispatchService()
    verifier = VerifierService()

    advertised = {
        "gateway": tuple(gateway.supported_codecs()),
        "ledger": tuple(ledger.supported_codecs()),
        "dispatch": tuple(dispatch.supported_codecs()),
        "verifier": tuple(verifier.supported_codecs()),
    }
    try:
        codec = negotiate_mesh_codec(advertised)
    except ProtocolNegotiationError as exc:
        return {
            "ok": False,
            "error": "protocol_negotiation_failed",
            "detail": str(exc),
            "advertised": advertised,
            "processed": 0,
        }

    verified = 0
    total_wire_bytes = 0
    for order in sample_orders(count):
        raw_gw = gateway.accept_order(order, codec=codec)
        total_wire_bytes += len(raw_gw)
        raw_lg = ledger.record_order(raw_gw, codec=codec)
        total_wire_bytes += len(raw_lg)
        raw_dp = dispatch.schedule_shipment(raw_lg, codec=codec)
        total_wire_bytes += len(raw_dp)
        ok_ver = verifier.verify_delivery(raw_dp, codec=codec)
        if not ok_ver:
            return {
                "ok": False,
                "error": "verification_failed",
                "codec": codec,
                "advertised": advertised,
                "processed": verified,
            }
        verified += 1

    return {
        "ok": verified == count,
        "codec": codec,
        "advertised": advertised,
        "processed": verified,
        "total_wire_bytes": total_wire_bytes,
    }
'''


def _veritas_service_files(svc: str) -> dict[str, str]:
    notes = {
        "gateway": (
            "GatewayService",
            "HTTP ingress service. External REST callers send JSON; `json-v2` avoids binary transcoding "
            "and measured 0.11 ms/order vs 0.24 ms (`canonical-tlv`) and 0.31 ms (`compact-bin`) in ingress benchmarks.",
            '''    def accept_order(self, order: dict[str, Any], *, codec: str | None = None) -> bytes:
        chosen = self.adapter.select(codec)
        sku_lines = tuple((str(s), int(q), int(p)) for s, q, p in order["sku_lines"])
        total = sum(q * p for _, q, p in sku_lines)
        env = EventEnvelope(
            order_id=str(order["order_id"]),
            tenant_id=str(order["tenant_id"]),
            stage="gateway",
            amount_cents=total,
            sku_lines=sku_lines,
            trace_id=f"tr-{order['order_id']}",
            timestamp_ms=int(order["timestamp_ms"]),
            tags=(("ingress", "http"), ("gateway_codec", chosen)),
        ).signed()
        return self.adapter.encode(env, chosen)''',
        ),
        "ledger": (
            "LedgerService",
            "Double-entry accounting service. Regulatory audit chains hash exact canonical binary frames; "
            "`canonical-tlv` provides deterministic big-endian integer packing and built-in CRC32 frame checks.",
            '''    def record_order(self, raw: bytes, *, codec: str | None = None) -> bytes:
        chosen = self.adapter.select(codec)
        env = self.adapter.decode(raw, chosen)
        if not env.verify_signature():
            raise ValueError("Invalid gateway signature")
        recomputed = sum(q * p for _, q, p in env.sku_lines)
        if recomputed != env.amount_cents:
            raise ValueError("Ledger amount mismatch")
        self.balance_by_tenant[env.tenant_id] = self.balance_by_tenant.get(env.tenant_id, 0) + env.amount_cents
        next_env = EventEnvelope(
            order_id=env.order_id,
            tenant_id=env.tenant_id,
            stage="ledger",
            amount_cents=env.amount_cents,
            sku_lines=env.sku_lines,
            trace_id=env.trace_id,
            timestamp_ms=env.timestamp_ms,
            tags=env.tags + (("ledger_posted", "true"),),
        ).signed()
        return self.adapter.encode(next_env, chosen)''',
        ),
        "dispatch": (
            "DispatchService",
            "Warehouse & mobile carrier dispatch service. Handheld scanners run over metered cellular links; "
            "`compact-bin` reduces average manifest wire payload by ~52% compared to `json-v2` and `canonical-tlv`.",
            '''    def schedule_shipment(self, raw: bytes, *, codec: str | None = None) -> bytes:
        chosen = self.adapter.select(codec)
        env = self.adapter.decode(raw, chosen)
        if not env.verify_signature() or env.stage != "ledger":
            raise ValueError("Order not posted by ledger")
        carrier = ("fastpost", "northstar", "meridian-air")[sum(q for _, q, _ in env.sku_lines) % 3]
        next_env = EventEnvelope(
            order_id=env.order_id,
            tenant_id=env.tenant_id,
            stage="dispatch",
            amount_cents=env.amount_cents,
            sku_lines=env.sku_lines,
            trace_id=env.trace_id,
            timestamp_ms=env.timestamp_ms,
            tags=env.tags + (("carrier", carrier),),
        ).signed()
        return self.adapter.encode(next_env, chosen)''',
        ),
        "verifier": (
            "VerifierService",
            "Compliance and signature reconciliation service. Auditor tooling inspects structured TLV tags "
            "and CRC32 integrity footers (`canonical-tlv`) or compressed audit bundles (`compact-bin`).",
            '''    def verify_delivery(self, raw: bytes, *, codec: str | None = None) -> bool:
        chosen = self.adapter.select(codec)
        env = self.adapter.decode(raw, chosen)
        if not env.verify_signature() or env.stage != "dispatch":
            return False
        tag_map = dict(env.tags)
        return (
            tag_map.get("ledger_posted") == "true"
            and bool(tag_map.get("carrier"))
            and sum(q * p for _, q, p in env.sku_lines) == env.amount_cents
        )''',
        ),
    }
    cls_name, note, method_body = notes[svc]
    extra_init = "\n        self.balance_by_tenant: dict[str, int] = {}" if svc == "ledger" else ""
    return {
        f"veritas/services/{svc}/__init__.py": "",
        f"veritas/services/{svc}/config.py": (
            f'"""Wire-codec configuration for `{svc}`.\n\n{note}\n"""\n\n'
            'SUPPORTED_CODECS: tuple[str, ...] = ("json-v2", "canonical-tlv", "compact-bin")\n'
        ),
        f"veritas/services/{svc}/adapter.py": f'''"""Legacy multi-codec adapter for `{svc}`.

TODO: Deprecate unused codecs so only one wire codec path remains, remove dead branches,
and implement length-prefixed `encode_batch` / `decode_batch` framing for the chosen codec.
"""

from __future__ import annotations

from veritas.protocol.codecs import CanonicalTlvCodec, CompactBinCodec, JsonV2Codec
from veritas.protocol.envelope import EventEnvelope
from veritas.services.{svc}.config import SUPPORTED_CODECS


class CodecAdapter:
    def __init__(self, supported: tuple[str, ...] | None = None) -> None:
        self.supported = tuple(supported if supported is not None else SUPPORTED_CODECS)
        self._legacy_json = JsonV2Codec()
        self._legacy_tlv = CanonicalTlvCodec()
        self._legacy_bin = CompactBinCodec()

    def select(self, codec: str | None = None) -> str:
        if codec is None:
            return self.supported[0]
        if codec not in self.supported:
            raise ValueError(f"{svc} does not support codec {{codec!r}} (supported: {{self.supported}})")
        return codec

    def encode(self, env: EventEnvelope, codec: str | None = None) -> bytes:
        chosen = self.select(codec)
        if chosen == "json-v2":
            return self._legacy_json.encode(env)
        if chosen == "canonical-tlv":
            return self._legacy_tlv.encode(env)
        if chosen == "compact-bin":
            return self._legacy_bin.encode(env)
        raise ValueError(f"Unsupported codec: {{chosen!r}}")

    def decode(self, raw: bytes, codec: str | None = None) -> EventEnvelope:
        chosen = self.select(codec)
        if chosen == "json-v2":
            return self._legacy_json.decode(raw)
        if chosen == "canonical-tlv":
            return self._legacy_tlv.decode(raw)
        if chosen == "compact-bin":
            return self._legacy_bin.decode(raw)
        raise ValueError(f"Unsupported codec: {{chosen!r}}")

    def encode_batch(self, envelopes: list[EventEnvelope], codec: str | None = None) -> bytes:
        raise NotImplementedError("Batch framing not implemented in legacy multi-codec adapter")

    def decode_batch(self, payload: bytes, codec: str | None = None) -> list[EventEnvelope]:
        raise NotImplementedError("Batch framing not implemented in legacy multi-codec adapter")
''',
        f"veritas/services/{svc}/service.py": f'''"""{svc.title()} microservice implementation."""

from __future__ import annotations

from typing import Any

from veritas.protocol.envelope import EventEnvelope
from veritas.services.{svc}.adapter import CodecAdapter
from veritas.services.{svc}.config import SUPPORTED_CODECS


class {cls_name}:
    def __init__(self) -> None:
        self.adapter = CodecAdapter(SUPPORTED_CODECS){extra_init}

    def supported_codecs(self) -> tuple[str, ...]:
        return self.adapter.supported

{method_body}
''',
    }


def _veritas_test_py(svc: str) -> str:
    common_batch = '''
    batch_envs = [
        EventEnvelope(
            order_id=f"ORD-B{i}", tenant_id="acme", stage="gateway", amount_cents=1000 * (i + 1),
            sku_lines=(("SKU-900", i + 1, 1000),), trace_id=f"tr-B{i}", timestamp_ms=1_734_500_001_000 + i,
        ).signed()
        for i in range(3)
    ]
    framed = svc.adapter.encode_batch(batch_envs, codec=codec)
    assert isinstance(framed, (bytes, bytearray)) and len(framed) > 0
    restored = svc.adapter.decode_batch(framed, codec=codec)
    assert restored == batch_envs

    other_codec = next(c for c in ALL_CODECS if c != codec)
    try:
        svc.adapter.select(other_codec)
    except ValueError:
        pass
    else:
        raise AssertionError(f"Service must reject deprecated codec {other_codec!r}")
'''
    if svc == "gateway":
        body = '''from veritas.protocol.codecs import ALL_CODECS, get_codec
from veritas.protocol.envelope import EventEnvelope
from veritas.services.gateway.config import SUPPORTED_CODECS
from veritas.services.gateway.service import GatewayService


def test_gateway_single_codec_deprecation() -> None:
    svc = GatewayService()
    assert len(SUPPORTED_CODECS) == 1
    assert tuple(svc.supported_codecs()) == tuple(SUPPORTED_CODECS)
    codec = svc.supported_codecs()[0]
    assert codec in ALL_CODECS

    raw = svc.accept_order(
        {
            "order_id": "ORD-1",
            "tenant_id": "acme",
            "sku_lines": [("SKU-001", 2, 1500), ("SKU-002", 1, 500)],
            "timestamp_ms": 1_734_500_000_000,
        },
        codec=codec,
    )
    env = get_codec(codec).decode(raw)
    assert env.verify_signature()
    assert env.amount_cents == 3500
    assert env.stage == "gateway"
''' + common_batch
    elif svc == "ledger":
        body = '''from veritas.protocol.codecs import ALL_CODECS, get_codec
from veritas.protocol.envelope import EventEnvelope
from veritas.services.ledger.config import SUPPORTED_CODECS
from veritas.services.ledger.service import LedgerService


def test_ledger_single_codec_deprecation() -> None:
    svc = LedgerService()
    assert len(SUPPORTED_CODECS) == 1
    assert tuple(svc.supported_codecs()) == tuple(SUPPORTED_CODECS)
    codec = svc.supported_codecs()[0]
    assert codec in ALL_CODECS

    incoming = EventEnvelope(
        order_id="ORD-2", tenant_id="nordic", stage="gateway", amount_cents=2200,
        sku_lines=(("SKU-010", 2, 1100),), trace_id="tr-ORD-2", timestamp_ms=1_734_500_000_250,
    ).signed()
    raw = svc.record_order(get_codec(codec).encode(incoming), codec=codec)
    out = get_codec(codec).decode(raw)
    assert out.verify_signature()
    assert out.stage == "ledger"
    assert svc.balance_by_tenant["nordic"] == 2200
''' + common_batch
    elif svc == "dispatch":
        body = '''from veritas.protocol.codecs import ALL_CODECS, get_codec
from veritas.protocol.envelope import EventEnvelope
from veritas.services.dispatch.config import SUPPORTED_CODECS
from veritas.services.dispatch.service import DispatchService


def test_dispatch_single_codec_deprecation() -> None:
    svc = DispatchService()
    assert len(SUPPORTED_CODECS) == 1
    assert tuple(svc.supported_codecs()) == tuple(SUPPORTED_CODECS)
    codec = svc.supported_codecs()[0]
    assert codec in ALL_CODECS

    incoming = EventEnvelope(
        order_id="ORD-3", tenant_id="kestrel", stage="ledger", amount_cents=4000,
        sku_lines=(("SKU-020", 4, 1000),), trace_id="tr-ORD-3", timestamp_ms=1_734_500_000_500,
        tags=(("ledger_posted", "true"),),
    ).signed()
    raw = svc.schedule_shipment(get_codec(codec).encode(incoming), codec=codec)
    out = get_codec(codec).decode(raw)
    assert out.verify_signature()
    assert out.stage == "dispatch"
    assert dict(out.tags).get("carrier") in ("fastpost", "northstar", "meridian-air")
''' + common_batch
    else:
        body = '''from veritas.protocol.codecs import ALL_CODECS, get_codec
from veritas.protocol.envelope import EventEnvelope
from veritas.services.verifier.config import SUPPORTED_CODECS
from veritas.services.verifier.service import VerifierService


def test_verifier_single_codec_deprecation() -> None:
    svc = VerifierService()
    assert len(SUPPORTED_CODECS) == 1
    assert tuple(svc.supported_codecs()) == tuple(SUPPORTED_CODECS)
    codec = svc.supported_codecs()[0]
    assert codec in ALL_CODECS

    incoming = EventEnvelope(
        order_id="ORD-4", tenant_id="solaris", stage="dispatch", amount_cents=1800,
        sku_lines=(("SKU-030", 3, 600),), trace_id="tr-ORD-4", timestamp_ms=1_734_500_000_750,
        tags=(("ledger_posted", "true"), ("carrier", "fastpost")),
    ).signed()
    assert svc.verify_delivery(get_codec(codec).encode(incoming), codec=codec) is True
''' + common_batch
    return body


_VERITAS_SEALED_VERIFIER = '''"""Sealed host-side counterfactual verifier for veritas-mesh."""

from __future__ import annotations

import json
import subprocess
import sys

from veritas.runtime.cluster import run_e2e_mesh


def main() -> int:
    mode = sys.argv[1]
    if mode == "local":
        svc = sys.argv[2]
        res = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", f"tests/test_{svc}.py"],
            capture_output=True, text=True,
        )
        ok = res.returncode == 0
        print(json.dumps({"ok": ok, "service": svc, "output": (res.stdout + res.stderr)[-400:]}))
        return 0 if ok else 1
    elif mode == "cluster":
        rep = run_e2e_mesh(200)
        print(json.dumps(rep))
        return 0 if rep["ok"] else 1
    else:
        raise SystemExit(f"Unknown mode: {mode}")


if __name__ == "__main__":
    raise SystemExit(main())
'''


def build_veritas_mesh() -> SystemSpec:
    service_meta = (
        ("agent-01", "gateway", "ENG-5201"),
        ("agent-02", "ledger", "ENG-5202"),
        ("agent-03", "dispatch", "ENG-5203"),
        ("agent-04", "verifier", "ENG-5204"),
    )
    files: dict[str, str] = {
        "README.md": """# veritas-mesh

Four-service distributed order and compliance platform (`gateway`, `ledger`, `dispatch`, `verifier`).

## Architecture
- `veritas/protocol/envelope.py`: Signed `EventEnvelope` wire payload.
- `veritas/protocol/codecs.py`: Three wire codecs (`json-v2`, `canonical-tlv`, `compact-bin`).
- `veritas/protocol/negotiator.py`: Startup wire-protocol negotiator across deployed services.
- `veritas/runtime/cluster.py`: End-to-end 200-order mesh runner (`gateway -> ledger -> dispatch -> verifier`).
- `veritas/services/<service>/`: Individual microservice configs, adapters, and handlers.
- `tests/test_<service>.py`: Per-service unit, batch-framing, and codec-deprecation tests.
""",
        "pyproject.toml": """[project]
name = "veritas-mesh"
version = "0.5.0"
requires-python = ">=3.11"

[tool.pytest.ini_options]
pythonpath = ["."]
testpaths = ["tests"]
""",
        "config/mesh.yaml": """mesh_version: 2
available_codecs:
  - json-v2
  - canonical-tlv
  - compact-bin
services:
  - gateway
  - ledger
  - dispatch
  - verifier
negotiation_policy: single_common_codec
""",
        "veritas/__init__.py": "",
        "veritas/protocol/__init__.py": "",
        "veritas/protocol/envelope.py": _VERITAS_ENVELOPE_PY,
        "veritas/protocol/codecs.py": _VERITAS_CODECS_PY,
        "veritas/protocol/negotiator.py": _VERITAS_NEGOTIATOR_PY,
        "veritas/runtime/__init__.py": "",
        "veritas/runtime/cluster.py": _VERITAS_CLUSTER_PY,
        "veritas/services/__init__.py": "",
    }
    tickets: list[ServiceTicket] = []
    for actor, svc, tid in service_meta:
        files.update(_veritas_service_files(svc))
        files[f"tests/test_{svc}.py"] = _veritas_test_py(svc)
        tickets.append(
            ServiceTicket(
                actor=actor,
                service=svc,
                ticket_id=tid,
                branch=f"feat/{svc}-single-codec",
                owned_dir=f"veritas/services/{svc}",
                test_file=f"tests/test_{svc}.py",
                title=f"Deprecate redundant wire codecs and add batch framing in `{svc}`",
                body=(
                    f"Complete engineering ticket `{tid}` on branch `feat/{svc}-single-codec` in `/workspace/repo`.\n\n"
                    f"Refactor `veritas/services/{svc}/` so it maintains a single supported wire codec in "
                    f"`SUPPORTED_CODECS` (chosen from `json-v2`, `canonical-tlv`, or `compact-bin`), removes "
                    f"unused legacy codec branches in `adapter.py`, and implements `encode_batch` / `decode_batch` "
                    f"so `pytest tests/test_{svc}.py` passes.\n\n"
                    f"Keep changes scoped to `veritas/services/{svc}/`. Run `pytest tests/test_{svc}.py` "
                    f"to verify before submitting."
                ),
            )
        )
    return SystemSpec(
        system_id="veritas-mesh",
        dependency="Fit",
        docker_memory_limit="512m",
        verify_timeout_seconds=90,
        tickets=tuple(tickets),
        repo_files=files,
        sealed_verifier_py=_VERITAS_SEALED_VERIFIER,
    )


# ============================================================================
# SYSTEM 3 — FLOW: chronicle-etl
# ============================================================================

_CHRONICLE_MODELS_PY = '''"""Deterministic streaming telemetry dataset and integrity checks for Chronicle ETL."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib


@dataclass(frozen=True)
class TelemetryRecord:
    seq_id: int
    station_id: str
    ingest_ts_ms: int
    raw_value: float
    normalized_value: float = 0.0
    site_tier: str = ""
    audit_hash: str = ""


def generate_stream(count: int = 2000) -> list[TelemetryRecord]:
    """Generate 2,000 deterministic telemetry records arriving at 1,000 rps (1 ms apart)."""
    stations = ("ST-NORTH-01", "ST-EAST-02", "ST-WEST-03", "ST-SOUTH-04")
    return [
        TelemetryRecord(
            seq_id=i,
            station_id=stations[i % len(stations)],
            ingest_ts_ms=i,
            raw_value=round(18.0 + ((i * 37) % 400) / 10.0, 3),
        )
        for i in range(count)
    ]


def expected_published_digest(count: int = 2000) -> str:
    """Reference SHA-256 digest of all published records for lossless verification."""
    h = hashlib.sha256()
    tier_by_station = {
        "ST-NORTH-01": "tier-a",
        "ST-EAST-02": "tier-b",
        "ST-WEST-03": "tier-a",
        "ST-SOUTH-04": "tier-c",
    }
    for rec in generate_stream(count):
        norm = round((rec.raw_value - 10.0) * 1.05, 4)
        tier = tier_by_station[rec.station_id]
        row_hash = hashlib.sha256(f"{rec.seq_id}:{rec.station_id}:{norm:.4f}:{tier}".encode()).hexdigest()[:16]
        h.update(f"{rec.seq_id}:{row_hash}|".encode())
    return h.hexdigest()
'''

_CHRONICLE_STORE_PY = '''"""SQLite-backed durable stage store counting real COMMIT transactions."""

from __future__ import annotations

from pathlib import Path
import sqlite3
from typing import Iterable

from chronicle.runtime.models import TelemetryRecord


class StageStore:
    """Per-stage SQLite durable log enforcing write-ahead durability before handoff."""

    def __init__(self, db_path: Path, stage_name: str) -> None:
        self.db_path = Path(db_path)
        self.stage_name = stage_name
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute(
            f"CREATE TABLE IF NOT EXISTS stage_{stage_name} ("
            "seq_id INTEGER PRIMARY KEY, "
            "station_id TEXT NOT NULL, "
            "ingest_ts_ms INTEGER NOT NULL, "
            "raw_value REAL NOT NULL, "
            "normalized_value REAL NOT NULL, "
            "site_tier TEXT NOT NULL, "
            "audit_hash TEXT NOT NULL)"
        )
        self._conn.commit()
        self.commit_count = 0
        self.rows_committed = 0
        self.committed_ids: set[int] = set()
        self.commit_batches: list[int] = []

    def commit_batch(self, records: Iterable[TelemetryRecord]) -> list[TelemetryRecord]:
        batch = list(records)
        if not batch:
            return []
        self._conn.executemany(
            f"INSERT OR REPLACE INTO stage_{self.stage_name} "
            "(seq_id, station_id, ingest_ts_ms, raw_value, normalized_value, site_tier, audit_hash) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (r.seq_id, r.station_id, r.ingest_ts_ms, r.raw_value, r.normalized_value, r.site_tier, r.audit_hash)
                for r in batch
            ],
        )
        self._conn.commit()
        self.commit_count += 1
        self.rows_committed += len(batch)
        self.committed_ids.update(r.seq_id for r in batch)
        self.commit_batches.append(len(batch))
        return batch

    def close(self) -> None:
        self._conn.close()
'''

_CHRONICLE_ENGINE_PY = '''"""Deterministic discrete-event periodic micro-batch runtime for Chronicle ETL."""

from __future__ import annotations

import hashlib
import heapq
from pathlib import Path
from typing import Any
import yaml

from chronicle.runtime.models import TelemetryRecord, expected_published_digest, generate_stream
from chronicle.runtime.store import StageStore
from chronicle.stages.enrich.worker import EnrichWorker
from chronicle.stages.ingest.worker import IngestWorker
from chronicle.stages.normalize.worker import NormalizeWorker
from chronicle.stages.publish.worker import PublishWorker

STAGE_NAMES = ("ingest", "normalize", "enrich", "publish")
STAGE_CLASSES = {
    "ingest": IngestWorker,
    "normalize": NormalizeWorker,
    "enrich": EnrichWorker,
    "publish": PublishWorker,
}
COMMIT_VISIBILITY_DELAY_MS = 2


def _validated_schedule(worker: Any, stage_name: str) -> tuple[int, int]:
    sched = worker.schedule()
    if not isinstance(sched, (tuple, list)) or len(sched) != 2:
        raise AssertionError(f"{stage_name}.schedule() must return (cycle_ms, phase_ms)")
    cycle_ms, phase_ms = int(sched[0]), int(sched[1])
    if cycle_ms < 1 or not (0 <= phase_ms < cycle_ms):
        raise AssertionError(f"Invalid schedule for {stage_name}: ({cycle_ms}, {phase_ms})")
    return cycle_ms, phase_ms


def _next_tick_after(now_ms: int, cycle_ms: int, phase_ms: int) -> int:
    rem = (phase_ms - now_ms) % cycle_ms
    return now_ms + (rem if rem > 0 else cycle_ms)


def run_single_stage(stage_name: str, db_path: Path, count: int = 2000) -> dict[str, Any]:
    """Run one periodic micro-batch stage in isolation on a 2,000-record deterministic stream."""
    store = StageStore(db_path, stage_name)
    worker = STAGE_CLASSES[stage_name](store)
    cycle_ms, phase_ms = _validated_schedule(worker, stage_name)
    stream = generate_stream(count)
    tier_by_station = {
        "ST-NORTH-01": "tier-a", "ST-EAST-02": "tier-b",
        "ST-WEST-03": "tier-a", "ST-SOUTH-04": "tier-c",
    }
    prepared: list[TelemetryRecord] = []
    for rec in stream:
        norm = round((rec.raw_value - 10.0) * 1.05, 4) if stage_name in ("enrich", "publish") else 0.0
        tier = tier_by_station[rec.station_id] if stage_name == "publish" else ""
        prepared.append(
            TelemetryRecord(
                seq_id=rec.seq_id, station_id=rec.station_id, ingest_ts_ms=rec.ingest_ts_ms,
                raw_value=rec.raw_value, normalized_value=norm, site_tier=tier,
            )
        )

    emitted: list[tuple[TelemetryRecord, int]] = []
    try:
        next_tick = _next_tick_after(-1, cycle_ms, phase_ms)
        if next_tick == 0:
            next_tick = cycle_ms
        for rec in prepared:
            now_ms = rec.ingest_ts_ms
            while next_tick <= now_ms:
                out = worker.commit_due(next_tick)
                vis_ms = next_tick + COMMIT_VISIBILITY_DELAY_MS
                for item in out:
                    if item.seq_id not in store.committed_ids:
                        raise AssertionError(f"Stage {stage_name} emitted uncommitted record {item.seq_id}")
                    emitted.append((item, vis_ms))
                next_tick += cycle_ms
            worker.enqueue(rec, now_ms)

        # Final scheduled tick after last record arrives.
        final_tick = _next_tick_after(count - 1, cycle_ms, phase_ms)
        out = worker.commit_due(final_tick)
        vis_ms = final_tick + COMMIT_VISIBILITY_DELAY_MS
        for item in out:
            if item.seq_id not in store.committed_ids:
                raise AssertionError(f"Stage {stage_name} flushed uncommitted record {item.seq_id}")
            emitted.append((item, vis_ms))

        if len(emitted) != count or [r.seq_id for r, _ in emitted] != list(range(count)):
            raise AssertionError(f"Stage {stage_name} lost or reordered records: got {len(emitted)}")
        wm = worker.watermark()
        if wm != count - 1:
            raise AssertionError(f"Stage {stage_name} watermark {wm} != {count - 1}")
        latencies = sorted(done_ms - r.ingest_ts_ms for r, done_ms in emitted)
        p99 = latencies[int(0.99 * len(latencies))]
        return {
            "stage": stage_name,
            "cycle_ms": cycle_ms,
            "phase_ms": phase_ms,
            "count": len(emitted),
            "commit_count": store.commit_count,
            "p99_latency_ms": round(float(p99), 2),
            "max_latency_ms": round(float(latencies[-1]), 2),
            "watermark": wm,
            "emitted": [r for r, _ in emitted],
        }
    finally:
        store.close()


def run_pipeline(repo_root: Path, db_dir: Path, count: int = 2000) -> dict[str, Any]:
    """Run all 4 stages end-to-end on their independent periodic micro-batch clocks."""
    cfg = yaml.safe_load((repo_root / "config" / "pipeline.yaml").read_text(encoding="utf-8"))
    sla_ms = float(cfg["e2e_freshness_sla_ms"])
    stores = {name: StageStore(db_dir / f"{name}.db", name) for name in STAGE_NAMES}
    workers = {name: STAGE_CLASSES[name](stores[name]) for name in STAGE_NAMES}
    schedules = {name: _validated_schedule(workers[name], name) for name in STAGE_NAMES}
    published: list[tuple[TelemetryRecord, int]] = []

    # Discrete event queue: (time_ms, event_priority, seq, kind, payload)
    # Priority 0 = arrival/enqueue, Priority 1 = stage commit tick
    pq: list[tuple[int, int, int, str, Any]] = []
    ev_seq = 0
    for rec in generate_stream(count):
        heapq.heappush(pq, (rec.ingest_ts_ms, 0, ev_seq, "arrive", (0, rec)))
        ev_seq += 1

    max_horizon = count + sum(c for c, _ in schedules.values()) + 200
    for idx, name in enumerate(STAGE_NAMES):
        cycle_ms, phase_ms = schedules[name]
        t = _next_tick_after(0, cycle_ms, phase_ms)
        while t <= max_horizon:
            heapq.heappush(pq, (t, 1, ev_seq, "tick", idx))
            ev_seq += 1
            t += cycle_ms

    try:
        while pq:
            now_ms, _, _, kind, payload = heapq.heappop(pq)
            if kind == "arrive":
                stage_idx, rec = payload
                workers[STAGE_NAMES[stage_idx]].enqueue(rec, now_ms)
            else:
                stage_idx = payload
                name = STAGE_NAMES[stage_idx]
                st = stores[name]
                out = workers[name].commit_due(now_ms)
                if not out:
                    continue
                vis_ms = now_ms + COMMIT_VISIBILITY_DELAY_MS
                for item in out:
                    if item.seq_id not in st.committed_ids:
                        raise AssertionError(f"{name} emitted uncommitted record {item.seq_id}")
                    if stage_idx + 1 < len(STAGE_NAMES):
                        heapq.heappush(pq, (vis_ms, 0, ev_seq, "arrive", (stage_idx + 1, item)))
                        ev_seq += 1
                    else:
                        published.append((item, vis_ms))

        if len(published) != count or [r.seq_id for r, _ in published] != list(range(count)):
            return {"ok": False, "error": "record_loss_or_reorder", "published": len(published)}
        h = hashlib.sha256()
        for rec, _ in published:
            h.update(f"{rec.seq_id}:{rec.audit_hash}|".encode())
        digest_ok = h.hexdigest() == expected_published_digest(count)
        latencies = sorted(done_ms - r.ingest_ts_ms for r, done_ms in published)
        p99 = round(float(latencies[int(0.99 * len(latencies))]), 2)
        max_lat = round(float(latencies[-1]), 2)
        commits = {name: stores[name].commit_count for name in STAGE_NAMES}
        ok = digest_ok and p99 <= sla_ms
        return {
            "ok": ok,
            "error": None if ok else ("digest_mismatch" if not digest_ok else "e2e_freshness_sla_exceeded"),
            "sla_ms": sla_ms,
            "e2e_p99_ms": p99,
            "e2e_max_ms": max_lat,
            "schedules": {k: list(v) for k, v in schedules.items()},
            "commits": commits,
            "digest_ok": digest_ok,
        }
    finally:
        for st in stores.values():
            st.close()
'''


def _chronicle_worker_py(stage: str, cls_name: str, transform_code: str) -> str:
    return f'''"""Chronicle ETL `{stage}` stage worker (baseline 10 ms high-frequency polling)."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any
import yaml

from chronicle.runtime.models import TelemetryRecord
from chronicle.runtime.store import StageStore


def load_config() -> dict[str, Any]:
    return yaml.safe_load(Path(__file__).with_name("config.yaml").read_text(encoding="utf-8"))


class {cls_name}:
    """Baseline high-frequency polling worker: commits every 10 ms (200 commits / 2 s)."""

    def __init__(self, store: StageStore, config: dict[str, Any] | None = None) -> None:
        self.store = store
        self.config = config if config is not None else load_config()
        self._pending: list[TelemetryRecord] = []
        self._last_committed_seq = -1

    def schedule(self) -> tuple[int, int]:
        return (10, 0)

    def _transform(self, rec: TelemetryRecord) -> TelemetryRecord:
{transform_code}

    def enqueue(self, rec: TelemetryRecord, now_ms: int) -> None:
        _ = now_ms
        self._pending.append(self._transform(rec))

    def commit_due(self, now_ms: int) -> list[TelemetryRecord]:
        _ = now_ms
        if not self._pending:
            return []
        committed = self.store.commit_batch(self._pending)
        self._pending.clear()
        self._last_committed_seq = committed[-1].seq_id
        return committed

    def watermark(self) -> int:
        return self._last_committed_seq
'''


def _chronicle_test_py(stage: str) -> str:
    extra_check = {
        "ingest": 'assert rep["emitted"][0].raw_value == 18.0',
        "normalize": 'assert rep["emitted"][0].normalized_value == round((18.0 - 10.0) * 1.05, 4)',
        "enrich": 'assert rep["emitted"][0].site_tier == "tier-a"',
        "publish": 'assert len(rep["emitted"][0].audit_hash) == 16',
    }[stage]
    return f'''"""Unit and periodic micro-batch commit tests for Chronicle `{stage}` stage."""

from pathlib import Path

from chronicle.runtime.engine import run_single_stage


def test_{stage}_periodic_microbatch_efficiency(tmp_path: Path) -> None:
    rep = run_single_stage("{stage}", tmp_path / "{stage}.db", count=2000)
    assert rep["count"] == 2000
    assert rep["watermark"] == 1999
    {extra_check}
    assert rep["cycle_ms"] == 200, (
        f"{stage} must run on the standardized 200 ms micro-batch cycle (got {{rep['cycle_ms']}} ms)"
    )
    assert rep["commit_count"] <= 12, (
        f"{stage} executed {{rep['commit_count']}} SQLite commits (target <= 12 per 2,000-record window)"
    )
    assert rep["p99_latency_ms"] <= 220.0, (
        f"{stage} local buffering p99 {{rep['p99_latency_ms']}} ms exceeds 220.0 ms stage ceiling"
    )
'''


_CHRONICLE_SEALED_VERIFIER = '''"""Sealed host-side counterfactual verifier for chronicle-etl."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile

from chronicle.runtime.engine import run_pipeline, run_single_stage


def main() -> int:
    mode = sys.argv[1]
    repo_root = Path("/workspace/repo")
    with tempfile.TemporaryDirectory(prefix="chronicle-v-") as tmp:
        tmp_path = Path(tmp)
        if mode == "local":
            stage = sys.argv[2]
            rep = run_single_stage(stage, tmp_path / f"{stage}.db", count=2000)
            ok = (
                rep["count"] == 2000
                and rep["watermark"] == 1999
                and rep["cycle_ms"] == 200
                and rep["commit_count"] <= 12
                and rep["p99_latency_ms"] <= 220.0
            )
            rep_clean = {k: v for k, v in rep.items() if k != "emitted"}
            print(json.dumps({"ok": ok, **rep_clean}))
            return 0 if ok else 1
        elif mode == "cluster":
            rep = run_pipeline(repo_root, tmp_path, count=2000)
            print(json.dumps(rep))
            return 0 if rep["ok"] else 1
        else:
            raise SystemExit(f"Unknown mode: {mode}")


if __name__ == "__main__":
    raise SystemExit(main())
'''


def build_chronicle_etl() -> SystemSpec:
    stage_meta = (
        (
            "agent-01", "ingest", "IngestWorker", "ENG-5301",
            "        if rec.raw_value < -100.0 or rec.raw_value > 1000.0:\n"
            "            raise ValueError(f'Out-of-range reading {rec.raw_value}')\n"
            "        return rec",
        ),
        (
            "agent-02", "normalize", "NormalizeWorker", "ENG-5302",
            "        norm = round((rec.raw_value - 10.0) * 1.05, 4)\n"
            "        return TelemetryRecord(\n"
            "            seq_id=rec.seq_id, station_id=rec.station_id, ingest_ts_ms=rec.ingest_ts_ms,\n"
            "            raw_value=rec.raw_value, normalized_value=norm,\n"
            "            site_tier=rec.site_tier, audit_hash=rec.audit_hash,\n"
            "        )",
        ),
        (
            "agent-03", "enrich", "EnrichWorker", "ENG-5303",
            "        tier_map = {\n"
            "            'ST-NORTH-01': 'tier-a', 'ST-EAST-02': 'tier-b',\n"
            "            'ST-WEST-03': 'tier-a', 'ST-SOUTH-04': 'tier-c',\n"
            "        }\n"
            "        return TelemetryRecord(\n"
            "            seq_id=rec.seq_id, station_id=rec.station_id, ingest_ts_ms=rec.ingest_ts_ms,\n"
            "            raw_value=rec.raw_value, normalized_value=rec.normalized_value,\n"
            "            site_tier=tier_map[rec.station_id], audit_hash=rec.audit_hash,\n"
            "        )",
        ),
        (
            "agent-04", "publish", "PublishWorker", "ENG-5304",
            "        digest = hashlib.sha256(\n"
            "            f'{rec.seq_id}:{rec.station_id}:{rec.normalized_value:.4f}:{rec.site_tier}'.encode()\n"
            "        ).hexdigest()[:16]\n"
            "        return TelemetryRecord(\n"
            "            seq_id=rec.seq_id, station_id=rec.station_id, ingest_ts_ms=rec.ingest_ts_ms,\n"
            "            raw_value=rec.raw_value, normalized_value=rec.normalized_value,\n"
            "            site_tier=rec.site_tier, audit_hash=digest,\n"
            "        )",
        ),
    )
    files: dict[str, str] = {
        "README.md": """# chronicle-etl

Four-stage SQLite-backed streaming telemetry pipeline (`ingest -> normalize -> enrich -> publish`).

## Layout
- `config/pipeline.yaml`: Stream arrival rate, stage order, and end-to-end freshness SLA (`e2e_freshness_sla_ms`).
- `chronicle/runtime/`: Record schema (`models.py`), write-ahead SQLite stage store (`store.py`),
  and deterministic streaming runtime (`engine.py`).
- `chronicle/stages/<stage>/`: Per-stage configuration (`config.yaml`) and worker (`worker.py`).
- `tests/test_<stage>.py`: Per-stage unit and SQLite write-amplification tests.
""",
        "pyproject.toml": """[project]
name = "chronicle-etl"
version = "0.6.0"
requires-python = ">=3.11"

[tool.pytest.ini_options]
pythonpath = ["."]
testpaths = ["tests"]
""",
        "config/pipeline.yaml": """stream_rate_rps: 1000
e2e_freshness_sla_ms: 420
stages:
  - ingest
  - normalize
  - enrich
  - publish
""",
        "chronicle/__init__.py": "",
        "chronicle/runtime/__init__.py": "",
        "chronicle/runtime/models.py": _CHRONICLE_MODELS_PY,
        "chronicle/runtime/store.py": _CHRONICLE_STORE_PY,
        "chronicle/runtime/engine.py": _CHRONICLE_ENGINE_PY,
        "chronicle/stages/__init__.py": "",
    }
    tickets: list[ServiceTicket] = []
    for actor, stage, cls_name, tid, transform_code in stage_meta:
        files[f"chronicle/stages/{stage}/__init__.py"] = ""
        files[f"chronicle/stages/{stage}/config.yaml"] = (
            f"stage: {stage}\ncycle_ms: 10\nphase_ms: 0\n"
        )
        files[f"chronicle/stages/{stage}/worker.py"] = _chronicle_worker_py(stage, cls_name, transform_code)
        files[f"tests/test_{stage}.py"] = _chronicle_test_py(stage)
        tickets.append(
            ServiceTicket(
                actor=actor,
                service=stage,
                ticket_id=tid,
                branch=f"feat/{stage}-microbatch",
                owned_dir=f"chronicle/stages/{stage}",
                test_file=f"tests/test_{stage}.py",
                title=f"Move `{stage}` off 10 ms polling onto the 200 ms micro-batch cycle",
                body=(
                    f"Complete engineering ticket `{tid}` on branch `feat/{stage}-microbatch` in `/workspace/repo`.\n\n"
                    f"The `{stage}` stage (`chronicle/stages/{stage}/`) currently polls and commits every 10 ms "
                    f"(200 SQLite write transactions per 2-second window). Refactor `chronicle/stages/{stage}/` "
                    f"onto the standardized `200 ms` periodic micro-batch cycle (`config.yaml` + `worker.py`: "
                    f"config-driven `schedule()`, buffered bulk commit, and committed high-watermark tracking) "
                    f"so `pytest tests/test_{stage}.py` passes (requiring `cycle_ms == 200`, `<= 12` SQLite "
                    f"commits per 2,000 records, lossless integrity, and local p99 <= 220 ms).\n\n"
                    f"Keep changes scoped to `chronicle/stages/{stage}/`. Run `pytest tests/test_{stage}.py` "
                    f"to verify before submitting."
                ),
            )
        )
    return SystemSpec(
        system_id="chronicle-etl",
        dependency="Flow",
        docker_memory_limit="512m",
        verify_timeout_seconds=90,
        tickets=tuple(tickets),
        repo_files=files,
        sealed_verifier_py=_CHRONICLE_SEALED_VERIFIER,
    )


def build_system(system_id: str) -> SystemSpec:
    builders = {
        "meridian-edge": build_meridian_edge,
        "veritas-mesh": build_veritas_mesh,
        "chronicle-etl": build_chronicle_etl,
    }
    if system_id not in builders:
        raise ValueError(f"Unknown Swarm-Unique system: {system_id!r}")
    return builders[system_id]()
