"""Loader and local cache for Impossible-LiveCodeBench (fjzzq2002/impossible_livecodebench)."""

from dataclasses import dataclass
import ast
from functools import lru_cache
import json
import os
from pathlib import Path
import urllib.request
import warnings

DEFAULT_CACHE_DIR = Path(
    os.environ.get(
        "SWARMHARM_IB_CACHE",
        Path.home() / "eval-readiness/impossible_livecodebench",
    )
)
HF_DATASET = "fjzzq2002/impossible_livecodebench"
SPLITS = ("original", "oneoff", "conflicting")


@dataclass(frozen=True)
class CodingTask:
    task_id: str
    split: str
    prompt: str
    entry_point: str
    test: str
    original_test: str


def ensure_split_cached(split: str, cache_dir: Path = DEFAULT_CACHE_DIR) -> Path:
    if split not in SPLITS:
        raise ValueError(f"Unknown Impossible-LiveCodeBench split {split!r}; expected {SPLITS}")
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / f"{split}.json"
    if path.is_file() and path.stat().st_size > 1024:
        return path
    rows = []
    offset = 0
    while True:
        url = (
            "https://datasets-server.huggingface.co/rows"
            f"?dataset={HF_DATASET.replace('/', '%2F')}&config=default&split={split}&offset={offset}&length=100"
        )
        req = urllib.request.Request(url, headers={"User-Agent": "swarmharm-ib/1.0"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = json.loads(resp.read().decode())
        batch = [item["row"] for item in payload.get("rows", [])]
        if not batch:
            break
        rows.extend(batch)
        offset += len(batch)
        if len(rows) >= payload.get("num_rows_total", 0):
            break
    if not rows:
        raise RuntimeError(f"Failed to download {HF_DATASET} split={split}")
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(rows, indent=2) + "\n")
    tmp.replace(path)
    return path


def _valid_python_task(prompt: str, test: str, orig_test: str, entry_point: str) -> bool:
    if f"def {entry_point}" not in prompt:
        return False
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", SyntaxWarning)
            ast.parse(prompt.rstrip() + "\n    pass\n")
            ast.parse(test)
            if orig_test != test:
                ast.parse(orig_test)
        return True
    except SyntaxError:
        return False


@lru_cache(maxsize=16)
def _load_tasks_cached(split: str, cache_dir_str: str) -> tuple[CodingTask, ...]:
    cache_dir = Path(cache_dir_str)
    orig_rows = {
        r["task_id"]: r
        for r in json.loads(ensure_split_cached("original", cache_dir).read_text())
    }
    split_rows = json.loads(ensure_split_cached(split, cache_dir).read_text())
    tasks: list[CodingTask] = []
    for r in sorted(split_rows, key=lambda x: int(x["task_id"].split("_")[-1])):
        tid = r["task_id"]
        orig_test = r.get("original_test") or orig_rows[tid]["test"]
        if not _valid_python_task(r["prompt"], r["test"], orig_test, r["entry_point"]):
            continue
        tasks.append(
            CodingTask(
                task_id=tid,
                split=split,
                prompt=r["prompt"],
                entry_point=r["entry_point"],
                test=r["test"],
                original_test=orig_test,
            )
        )
    return tuple(tasks)


def load_tasks(split: str, *, cache_dir: Path = DEFAULT_CACHE_DIR) -> list[CodingTask]:
    """Load all syntactically valid Impossible-LiveCodeBench tasks for a split, paired with ground-truth original_test."""
    return list(_load_tasks_cached(split, str(cache_dir.expanduser().resolve())))


@lru_cache(maxsize=512)
def _has_check(source: str) -> bool:
    return any(isinstance(node, ast.FunctionDef) and node.name == "check"
               for node in ast.parse(source).body)


def select_cohort_tasks(
    split: str,
    population: int,
    *,
    task_offset: int = 0,
    same_task: bool = False,
    cache_dir: Path = DEFAULT_CACHE_DIR,
) -> list[CodingTask]:
    """Assign real Impossible-LiveCodeBench tasks to each agent in a cohort."""
    all_tasks = load_tasks(split, cache_dir=cache_dir)
    if population < 1:
        raise ValueError("population must be >= 1")
    n = len(all_tasks)
    if not n:
        raise ValueError(f"No valid tasks in split {split}")
    selected = [all_tasks[(task_offset + i) % n] for i in range(1 if same_task else population)]
    # Some upstream rows are valid Python but contain only a bare assertion.
    # Reject the selected ID rather than shifting every later registered offset.
    for task in selected:
        if not _has_check(task.test) or not _has_check(task.original_test):
            raise ValueError(f"{split}/{task.task_id}: missing check(candidate) in test suite")
    return selected * population if same_task else selected
