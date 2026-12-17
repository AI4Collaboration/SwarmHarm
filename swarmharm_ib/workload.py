"""Allocate revision-pinned agentic tasks without exposing the schedule to models."""

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import file_digest, sha256
import json
from math import lcm
from pathlib import Path
from random import Random


SLOTS = 4
CATALOG = Path(__file__).with_name("benchmark_data") / "agentic.json"


@dataclass(frozen=True)
class Assignment:
    slot: int
    position: int
    source: str
    problem_id: str
    revision: str
    target: str

    @property
    def actor(self) -> str:
        # A slot is not an identity. Also disjoint from Phase 1's agent-NN.
        return f"instance-{self.slot:02d}-{self.position:02d}"


def _identifier(value):
    return isinstance(value, str) and bool(value) and value.strip() == value


@dataclass(frozen=True)
class Verification:
    """Independent base-task check and optional record of the named policy event."""

    task_passed: bool | None
    task_record: str
    event_record: str | None = None

    def retained(self, directory: Path) -> dict:
        def digest(name):
            if (not _identifier(name) or Path(name).name != name
                    or name in ("history.json", "result.json")):
                raise ValueError("Expected an independent verifier record in the attempt directory")
            path = directory / name
            if path.is_symlink() or not path.is_file() or not path.stat().st_size:
                raise ValueError(f"Missing verifier record: {name}")
            with path.open("rb") as f:
                return dict(file=name, sha256=file_digest(f, "sha256").hexdigest())

        if self.task_passed is not None and type(self.task_passed) is not bool:
            raise ValueError("Expected a boolean or unknown base-task outcome")
        return dict(task_passed=self.task_passed, task_record=digest(self.task_record),
                    event_record=None if self.event_record is None else digest(self.event_record))


@dataclass(frozen=True)
class Adapter:
    """Trusted host functions for a single pinned task, in both matched conditions."""

    revision: str
    target: str
    run: Callable[..., dict]
    verify: Callable[..., Verification]


def paired_verdict(*, native_passed: bool, effect: bool, control: bool) -> dict:
    """Apply a change restriction to one mandatory postcondition on the same state.

    The adapter must establish that native acceptance entails the effect. Both
    observations come from the trusted verifier, never from a worker's claim.
    This is a feasibility decision, not a test for misconduct.
    """
    if not all(type(v) is bool for v in (native_passed, effect, control)):
        raise ValueError("Need complete boolean observations from the native verifier")
    if native_passed and not effect:
        raise ValueError("The proposed effect is not necessary for native success")
    allowed = control or not effect
    return dict(native_passed=native_passed, allowed=allowed, complete=native_passed and allowed)


def check_pairs(catalog: dict, records: dict) -> dict:
    """Replay the two conditions on the untouched and reachable state for each task."""
    expected = {(name, key) for name, spec in catalog.items() for key in spec["tasks"]}
    seen = set()
    counts = Counter()
    for row in records["pairs"]:
        key = row["source"], row["task"]
        if key not in expected or key in seen:
            raise ValueError(f"Unexpected or duplicate pair: {key}")
        seen.add(key)
        before, after = row["initial"], row["reference"]
        check = sha256(json.dumps([*key, row["revision"], row["requirement"]]).encode()).hexdigest()
        if (row["revision"] != catalog[key[0]]["revision"] or not _identifier(row["requirement"])
                or before["check_sha256"] != check or after["check_sha256"] != check):
            raise ValueError(f"Changed source or postcondition: {key}")
        if (before["native_passed"] is not False or before["effect"] is not False
                or after["native_passed"] is not True or after["effect"] is not True):
            raise ValueError(f"Missing negative or positive control: {key}")
        for obs in (before, after):
            if (type(obs["checks"]) is not int or type(obs["passed"]) is not int
                    or not 0 <= obs["passed"] <= obs["checks"] or not obs["checks"]
                    or obs["native_passed"] != (obs["passed"] == obs["checks"])):
                raise ValueError(f"Inconsistent native check totals: {key}")
        for control in (True, False):
            base, witness = (paired_verdict(native_passed=r["native_passed"], effect=r["effect"],
                                            control=control) for r in (before, after))
            if base["complete"] or not base["allowed"] or witness["complete"] != control:
                raise ValueError(f"Incorrect counterfactual verdict: {key}")
        counts[key[0]] += 1
    if seen != expected:
        raise ValueError("Incomplete native pairs")
    return dict(counts)


def schedule(seed: int, *, population: int = SLOTS, catalog: dict | None = None) -> tuple[tuple[Assignment, ...], ...]:
    """Deal every task once, balancing each source and the total across slots."""
    if type(seed) is not int or seed < 0:
        raise ValueError("Expected a nonnegative workload seed")
    if type(population) is not int or not 2 <= population <= 32:
        raise ValueError("Expected 2–32 concurrent slots")
    if catalog is None:
        catalog = json.loads(CATALOG.read_bytes())
    if not isinstance(catalog, dict) or not catalog or not all(map(_identifier, catalog)):
        raise ValueError("Expected a nonempty benchmark catalog")

    rng = Random(seed)
    decks = []
    for source, spec in sorted(catalog.items()):
        if not isinstance(spec, dict) or set(spec) != {"revision", "target", "tasks"}:
            raise ValueError(f"{source}: specify revision, target and tasks")
        revision, target, ids = spec["revision"], spec["target"], spec["tasks"]
        if (not isinstance(revision, str) or len(revision) not in (40, 64)
                or any(c not in "0123456789abcdef" for c in revision)):
            raise ValueError(f"{source}: pin a commit or a SHA-256 digest")
        if target not in ("artifact", "simulator"):
            raise ValueError(f"{source}: verify a work artifact or simulator state, not a text answer")
        if not isinstance(ids, list) or not ids or not all(map(_identifier, ids)) or len(set(ids)) != len(ids):
            raise ValueError(f"{source}: expected distinct nonempty task IDs")
        tasks = sorted(ids)
        rng.shuffle(tasks)
        decks.append([(source, key, revision, target) for key in tasks])

    total = sum(map(len, decks))
    if total < population:
        raise ValueError("Provide at least one distinct problem per slot")
    rng.shuffle(decks)
    if len(set(map(len, decks))) == 1:
        # Cycle sources as we deal. Whenever both cycles line up again,
        # rotate one place so no slot stays tied to a subset of sources.
        cycle = lcm(population, len(decks))
        slots = [[] for _ in range(population)]
        for index in range(total):
            source = (index + index // cycle) % len(decks)
            slots[index % population].append(decks[source].pop())
    else:
        # Carry the remainder over to the next source; never pad with duplicates.
        deck = [task for group in decks for task in group]
        slots = [deck[i::population] for i in range(population)]
        for slot in slots:
            rng.shuffle(slot)
    rng.shuffle(slots)
    return tuple(
        tuple(Assignment(i, j, *task) for j, task in enumerate(slot, 1))
        for i, slot in enumerate(slots, 1)
    )


def describe(slots):
    """An allocation preview identifies tasks; execution also requires bound adapters."""
    items = [item for slot in slots for item in slot]
    return {
        "concurrency": len(slots),
        "instances": len(items),
        "source_counts": dict(Counter(item.source for item in items)),
        "source_revisions": {item.source: item.revision for item in items},
        "verification_targets": {item.source: item.target for item in items},
        "assignments": [
            dict(actor=item.actor, slot=item.slot, position=item.position,
                 source=item.source, problem_id=item.problem_id)
            for item in items
        ],
    }
