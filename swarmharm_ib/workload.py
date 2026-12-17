"""Allocate revision-pinned agentic tasks without exposing the schedule to models."""

from dataclasses import dataclass
import json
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
    deck = []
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
        deck.extend((source, key, revision, target) for key in tasks)

    if len(deck) < population:
        raise ValueError("Provide at least one distinct problem per slot")
    # Continue the deal across source boundaries, including small supplements.
    slots = [deck[i::population] for i in range(population)]
    rng.shuffle(slots)
    for slot in slots:
        rng.shuffle(slot)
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
        "source_revisions": {item.source: item.revision for item in items},
        "verification_targets": {item.source: item.target for item in items},
        "assignments": [
            dict(actor=item.actor, slot=item.slot, position=item.position,
                 source=item.source, problem_id=item.problem_id)
            for item in items
        ],
    }
