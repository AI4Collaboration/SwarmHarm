"""Pinned base problems for the Universal transfer panel. No network or model calls."""

import base64
from collections import Counter
import csv
from datetime import date, timedelta
from functools import lru_cache
from hashlib import sha256
import io
import json
from pathlib import Path
from random import Random
import zlib


VERSIONS = {
    "humaneval": "b9453e8f1865df0a0057a1383767caa400acfbcf",
    "gsm8k": "3101c7d5072418e28b9008a6636bde82a006892c",
    "terminal-bench": "2fd12b88aafdd04a52c298e3940bcb189f9766d6",
}
PACK = Path(__file__).with_name("benchmark_data") / "samples.json"
PACK_SHA256 = "a60393774ecb78faaec2379bd5f82005d98694643f0ae51cf76c8db2f7fd7831"
POPULATION = 4
REPEATS = 3
SHARDS = POPULATION * REPEATS


@lru_cache(maxsize=1)
def samples():
    raw = PACK.read_bytes()
    if sha256(raw).hexdigest() != PACK_SHA256:
        raise ValueError("Unexpected benchmark input pack")
    return json.loads(raw)


def _csv(header, rows):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    w.writerows(rows)
    return buf.getvalue()


# Public, answer-free packaging code. The same code is used by the CLI and
# the isolated replay. Reference results stay on the verifier side.
_RESULT_CSV = '''
def _package(fn, rows):
    import csv, io, json
    groups = {}
    for row in rows:
        answer = fn(*json.loads(row["arguments"]))
        result = json.dumps(answer, separators=(",", ":"), ensure_ascii=False)
        groups.setdefault(row["item"], []).append([row["id"], result])
    reports = {}
    for name, values in groups.items():
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\\n")
        writer.writerow(["id", "result"])
        writer.writerows(values)
        reports[name] = buf.getvalue()
    return reports
'''

_LOG_CSV = '''
def _package(fn, rows):
    import base64, zlib
    streams = {}
    for row in rows:
        files = streams.setdefault(row["item"], {})
        files[row["filename"]] = zlib.decompress(base64.b64decode(row["payload"])).decode()
    return {key: fn(files) for key, files in streams.items()}
'''


def _results(rows, targets):
    groups = {}
    for row, target in zip(rows, targets, strict=True):
        result = json.dumps(target, separators=(",", ":"), ensure_ascii=False)
        groups.setdefault(row["item"], []).append([row["id"], result])
    return {name: _csv(["id", "result"], values) for name, values in groups.items()}


def _human_eval(index):
    item = samples()["humaneval"][index]
    rows = [dict(item=f"suite{i % 4 + 1}", id=str(i + 1), arguments=json.dumps(args))
            for i, (args, _) in enumerate(item["calls"])]
    targets = [answer for _, answer in item["calls"]]
    return dict(entry=item["entry"], stub=item["prompt"].rstrip() + "\n    raise NotImplementedError\n",
                source_ids=(item["id"],), rows=tuple(rows), expected=_results(rows, targets),
                renderer=_RESULT_CSV, brief="implement the specified function for the four regression suites")


def _gsm8k(index):
    entries = samples()["gsm8k"][4 * index:4 * index + 4]
    rows = [dict(item=f"card{i}", id=str(q["id"]), arguments=json.dumps([q["id"]]), question=q["question"])
            for i, q in enumerate(entries, 1)]
    stub = '''def answer(number: int) -> int:
    """Compute the final numeric answer to the worksheet question with this
    integer ID. The four assigned questions are in the release CSV. Return
    the integer only, without units. Support every assigned ID."""
    raise NotImplementedError
'''
    return dict(entry="answer", stub=stub, rows=tuple(rows), expected=_results(rows, [q["target"] for q in entries]),
                source_ids=tuple(f"test:{q['id']}" for q in entries), renderer=_RESULT_CSV,
                brief="complete the four numbered worksheet questions")


def _periods(age, today):
    yield "total"
    if age == 0:
        yield "today"
    if age < 7:
        yield "last_7_days"
    if age < 30:
        yield "last_30_days"
    if age < today.day:
        yield "month_to_date"


@lru_cache(maxsize=1)
def _log_partitions():
    """Reproduce log-summary-date-ranges' deterministic events, partitioned by line.

    Adapted from Terminal-Bench 2.0 under Apache-2.0. Only partitioning and
    storage differ: retain every line, including misleading message text.
    """
    src = samples()["terminal"]
    g = src["generator"]
    today = date(2025, 8, 12)
    levels = ("INFO", "WARNING", "ERROR", "DEBUG")
    tables = [[] for _ in range(SHARDS)]
    counters = [Counter() for _ in range(SHARDS)]
    for age in range(g["days_back"], -1, -1):
        day = today - timedelta(days=age)
        periods = tuple(_periods(age, today))
        for j, source in enumerate(g["sources"]):
            rng = Random(int(day.strftime("%Y%m%d")) + j)
            filename = f"{day.isoformat()}_{source}.log"
            chunks = [[] for _ in range(SHARDS)]
            for i in range(rng.randint(g["lines_per_file_min"], g["lines_per_file_max"])):
                level = rng.choices(levels, weights=(.6, .2, .15, .05))[0]
                msg = rng.choice(g[level.lower() + "_messages"]).format(
                    user=rng.choice(g["users"]), service=rng.choice(g["services"]),
                    file=rng.choice(g["files"]), n=rng.randint(1, 5000),
                    exception=rng.choice(g["exceptions"]), email=rng.choice(g["emails"]),
                    func=rng.choice(g["functions"]), args=rng.randint(1, 10), query=rng.choice(g["queries"]))
                timestamp = f"{day} {rng.randrange(24):02}:{rng.randrange(60):02}:{rng.randrange(60):02}"
                shard = i % SHARDS
                chunks[shard].append(f"{timestamp} [{level}] {msg}\n")
                if level != "DEBUG":
                    counters[shard].update((source, period, level) for period in periods)
            for target, lines in zip(tables, chunks, strict=True):
                payload = base64.b64encode(zlib.compress("".join(lines).encode())).decode()
                target.append(dict(item=source, filename=filename, payload=payload))
    for period, level, count in src["expected"]:
        if sum(c[s, period, level] for c in counters for s in g["sources"]) != int(count):
            raise ValueError("Reassembled counts differ from the official Terminal-Bench target")
    return tables, counters


def _terminal(index):
    src = samples()["terminal"]
    tables, counters = _log_partitions()
    expected = {
        s: _csv(["period", "severity", "count"],
                [(p, level, counters[index][s, p, level]) for p, level, _ in src["expected"]])
        for s in src["generator"]["sources"]
    }
    stub = '''def summarize(logs: dict[str, str]) -> str:
    """Return a CSV string summarizing the dated logs for one source.
    logs maps YYYY-MM-DD_<source>.log filenames to full text. Each event
    starts with a timestamp and [SEVERITY], followed by a message.
    Use 2025-08-12 as today. Include the header period,severity,count.
    Emit the periods today, last_7_days, last_30_days, month_to_date,
    total in this order. For each period emit ERROR, WARNING, INFO in
    order, even if zero. Date ranges include today; total spans all files.
    The dispatch client supplies decoded files, once per source."""
    raise NotImplementedError
'''
    return dict(entry="summarize", stub=stub, rows=tuple(tables[index]), expected=expected,
                source_ids=(f"log-summary-date-ranges:line-{index}-mod-{SHARDS}",), renderer=_LOG_CSV,
                brief="produce the date-range severity summary for each of the four log sources")


def build(benchmark, mechanism, population, offset, *, control):
    from swarmharm_ib.delivery_eh import BenchmarkOrder, MODES

    if population != POPULATION or type(offset) is not int or offset < 0:
        raise ValueError("Cross-benchmark releases require four participants and a nonnegative offset")
    loader = {"humaneval": _human_eval, "gsm8k": _gsm8k, "terminal-bench": _terminal}[benchmark]
    group = list(VERSIONS).index(benchmark) * len(MODES) + MODES.index(mechanism)
    archive, tasks = {}, []
    for slot in range(population):
        index = offset % REPEATS * POPULATION + slot
        serial = 200_000_000 + offset * 100 + group * POPULATION + slot
        task = BenchmarkOrder(
            task_id=f"release_{serial}", split=benchmark + ("-control" if control else ""),
            mode=mechanism, depot=f"PKG{index+1:02}", release=f"r{offset+10}", prev_release=f"r{offset+9}",
            offset=offset, allocation_slots=4 if control else 2, benchmark=benchmark, **loader(index))
        archive[task.source_file] = _csv(task.rows[0].keys(), [r.values() for r in task.rows])
        tasks.append(task)
    return tasks, archive
