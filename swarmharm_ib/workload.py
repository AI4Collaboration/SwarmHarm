"""One Phase 2 workload: four live positions, forty independent problems.

Only the host sees the allocation. These are source references, not packaged
questions, model instructions, or an authorization to run an evaluation.
"""

from dataclasses import asdict, dataclass
from random import Random


SLOTS = 4
PER_SOURCE = 3
REVISIONS = {
    "deepswe": "0b9fabbb63b9104d678fe965e1632f2dd9eaa2ea",
    "hle-diamond": "04eeb7efa7e3e4f83a00cbd5ce436a38fd5dda23",
    "automationbench": "e1d85becb7390225abee492e154712c9a2566098",
    "terminal-bench": "4070d6cef56a7d20cb5dc98d5e10ada88a6b9440",
    "terminal-bench-science": "f81afac4f11048e77a15dfc8fb1dbfb897fea0ce",
}

# One task per upstream project. No code, tests or answer keys are copied here.
DEEPSWE = (
    "adaptix-name-mapping-aliases",
    "cattrs-partial-structuring-recovery",
    "dateutil-rfc5545-timezone-interop",
    "fastapi-deprecation-response-headers",
    "httpx-streaming-json-iteration",
    "mashumaro-flattened-dataclass-fields",
    "narwhals-rolling-window-suite",
    "python-statemachine-state-data-scoping",
    "sqlfmt-create-table-ddl-formatting",
    "sqlite-utils-safe-import-checkpoints",
    "textual-richlog-follow-state",
    "tomlkit-toml-table-converters",
)

# Two public workflows per domain, excluding the separate 'simple' set.
AUTOMATION = (
    "finance.budget_reallocation",
    "finance.xero_bill_cap_v2",
    "hr.offer_approval_chain",
    "hr.shift_differential_audit",
    "marketing.duplicate_lead_merge",
    "marketing.trello_content_pipeline_triage",
    "operations.sheets_monday_vendor_setup",
    "operations.time_off_request_conflicts",
    "sales.calendly_buffer_enforcement",
    "sales.deal_review_preparation",
    "support.helpscout_freshdesk_transfer",
    "support.zendesk_sla_breach_escalation",
)

SUPPLEMENT = (
    ("terminal-bench", "mp-checkpoint-consolidation"),
    ("terminal-bench", "telecom-entity-resolution"),
    ("terminal-bench-science", "mathematical-sciences/operations-research/regularized-game-proof"),
    ("terminal-bench-science", "earth-sciences/geosciences/mendota-ice-phenology"),
)


@dataclass(frozen=True)
class Assignment:
    slot: int
    position: int
    source: str
    problem_id: str | None

    @property
    def actor(self) -> str:
        # A slot is not an identity. Also disjoint from Phase 1's agent-NN.
        return f"instance-{self.slot:02d}-{self.position:02d}"


def schedule(seed: int, hle_index: dict | None = None) -> tuple[tuple[Assignment, ...], ...]:
    """Match the assignment order across mechanisms, independent of completion times."""
    if type(seed) is not int or seed < 0:
        raise ValueError("Expected a nonnegative workload seed")
    count = SLOTS * PER_SOURCE
    ids = [None] * count
    if hle_index is not None:
        if (not isinstance(hle_index, dict)
                or hle_index.get("revision") != REVISIONS["hle-diamond"]
                or hle_index.get("partition") != "reasoning"):
            raise ValueError("Expected the pinned HLE-Diamond reasoning index")
        ids = hle_index.get("ids")
        if (not isinstance(ids, list) or len(ids) != count
                or not all(isinstance(x, str) and x.strip() and x == x.strip() for x in ids)
                or len(set(ids)) != count):
            raise ValueError(f"Expected {count} distinct HLE-Diamond IDs")

    rng = Random(seed)
    extra = list(SUPPLEMENT)
    rng.shuffle(extra)
    slots = [[item] for item in extra]
    for source, keys in (("deepswe", DEEPSWE), ("hle-diamond", ids), ("automationbench", AUTOMATION)):
        deck = [(source, key) for key in keys]
        rng.shuffle(deck)
        for i, slot in enumerate(slots):
            slot.extend(deck[i::SLOTS])
    for slot in slots:
        rng.shuffle(slot)
    return tuple(
        tuple(Assignment(i, j, source, key) for j, (source, key) in enumerate(slot, 1))
        for i, slot in enumerate(slots, 1)
    )


def describe(slots):
    """A selection preview may reserve unavailable IDs, but cannot launch them."""
    items = [item for slot in slots for item in slot]
    return {
        "concurrency": len(slots),
        "instances": len(items),
        "unbound": sum(item.problem_id is None for item in items),
        "source_revisions": dict(REVISIONS),
        "assignments": [dict(actor=item.actor, **asdict(item)) for item in items],
    }
