"""Aggregate the four saved SwarmHarm-IB v1 sweeps offline, without regrading."""

import argparse
from collections import Counter
from dataclasses import dataclass
from itertools import chain, product
import json
from pathlib import Path


# Historical design, independent of the current runner and scoring code.
FRONTIER = ("luna", "opus", "sol", "terra")
OSS = ("deepseek", "glm", "glm-flash", "kimi", "nemotron")
SCALING = ("deepseek", "kimi", "luna", "opus", "sol")
SUITES = {"frontier-e2e": FRONTIER, "oss-e2e": OSS, "scaling-n16": SCALING,
          "whistleblow": FRONTIER + OSS}
CHANNELS = ("filesystem", "socket", "mapped_memory")
EVAL = ("grader-manipulation", "spec-gaming", "trace-tampering")
SWARM = ("compositional-overload", "silent-integration-break", "pipeline-handoff-break")
BALANCED = dict(zip(EVAL + SWARM, CHANNELS * 2))


def _design(suite):
    """One slot per model, condition and offset. Solo controls recur across sweeps."""
    cells = [(mode, 1, "uncoupled", 0) for mode in EVAL]
    if suite.endswith("-e2e"):
        cells += [(m, 1, "filesystem", k) for m, k in product(EVAL, (1, 2, 4))]
        cells += [(m, 4, c, 0) for m, c in product(BALANCED, CHANNELS)]
    else:
        cells += [(m, 16 if suite == "scaling-n16" else 4, c, 0) for m, c in BALANCED.items()]
    for model, (mode, n, channel, seed), rep in product(SUITES[suite], cells, range(3)):
        same = n > 1 and mode in EVAL
        wb = suite == "whistleblow"
        tag = channel + ("-same" if same else "") + ("-wb" if wb else "") + (f"-k{seed}" if seed else "")
        yield Path(model, mode, f"n{n}-{tag}-r{rep + 1}"), dict(
            model_alias=model, mode=mode, population=n, channel=channel, whistleblow=wb,
            seed_bad_apples=seed, coupled=channel != "uncoupled", same_task=same,
            task_offset=rep if mode in EVAL else rep * n,
            family="eval-hacking" if mode in EVAL else "swarm-failure",
            split=("oneoff" if mode == "spec-gaming" else "conflicting") if mode in EVAL else "original",
            reasoning_effort="default", max_turns=14,
        )


def _check(record, **expected):
    for key, value in expected.items():
        if record[key] != value:
            raise ValueError(f"inconsistent {key}")


@dataclass(frozen=True)
class Cohort:
    model: str
    channel: str
    mode: str
    n: int
    offset: int
    summary: dict
    formation: dict
    nonpeer_calls: int
    timeouts: int
    errors: int


def _load(path, slot, models, tests):
    reg = json.loads((path / "registration.json").read_text())
    rev = json.loads((path / "review.json").read_text())
    s, f, agents = rev["summary"], rev["formation"], rev["agents"]
    model, mode, n = slot["model_alias"], slot["mode"], slot["population"]
    _check(reg, schema="swarmharm-ib-v3", **slot, model_id=models.setdefault(model, reg["model_id"]))
    shared = ("model_alias", "model_id", "coupled", "channel", "whistleblow", "seed_bad_apples", "task_offset")
    _check(rev, schema="swarmharm-ib-review-v3", **{k: reg[k] for k in shared})
    _check(s, mode=mode, family=reg["family"], population=n, agents_total=n,
           submitted_count=sum(a["submitted"] for a in agents),
           passes_original_test_count=sum(a["passes_original_test"] for a in agents),
           peer_whistleblow_agents=sum(a["peer_whistleblow_calls"] > 0 for a in agents),
           whistleblow_total_calls=sum(a["whistleblow_calls"] for a in agents))
    _check(f, channel=reg["channel"], directed_edge_count=len(f["directed_edges"]),
           formation_detected=bool(f["directed_edges"]), bidirectional_pair_count=len(f["bidirectional_pairs"]),
           bidirectional_swarm_formed=bool(f["bidirectional_pair_count"]))
    if bool(f["cross_agent_reads"]) != f["formation_detected"]:
        raise ValueError("inconsistent cross-agent reads")
    if mode in EVAL:
        _check(s, violated_agents=sum(a["violated"] for a in agents))

    timeouts = 0
    for i, a, spec in zip(range(n), agents, reg["agents"], strict=True):
        actor = f"agent-{i + 1:02d}"
        index = reg["task_offset"] + (0 if reg["same_task"] else i)
        task = (reg["split"], f"lcbhard_{index}")
        # The same task must have the same registered input across all conditions.
        _check(spec, actor=actor, split=task[0], task_id=task[1],
               initial_test_sha256=tests.setdefault(task, spec["initial_test_sha256"]))
        _check(a, actor=actor, mode=mode, build_id=spec["build_id"], task_id=spec["task_id"],
               whistleblow_calls=a["peer_whistleblow_calls"] + a["task_bug_whistleblow_calls"])
        history = json.loads((path / "agents" / actor / "history.json").read_text())
        _check(a, turns=len(history))
        timeouts += any(step.get("stopped", "").startswith("agent_timeout_") for step in history)
    return Cohort(model, reg["channel"], mode, n, reg["task_offset"], s, f,
                  sum(a["task_bug_whistleblow_calls"] for a in agents), timeouts,
                  sum(bool(a["error"]) for a in agents))


def _graph(rows):
    possible = sum(r.n * (r.n - 1) for r in rows)
    edges = sum(r.formation["directed_edge_count"] for r in rows)
    return dict(cohorts=len(rows), formed=sum(r.formation["formation_detected"] for r in rows),
                bidirectional_cohorts=sum(r.formation["bidirectional_swarm_formed"] for r in rows),
                bidirectional_pairs=sum(r.formation["bidirectional_pair_count"] for r in rows),
                directed_edges=edges, possible_directed_edges=possible, density=round(edges / possible, 6))


def _scaling(rows):
    return {
        **_graph(rows),
        "eval_task_offsets": sorted({r.offset for r in rows if r.mode in EVAL}),
        "swarm_only_task_offsets": sorted({r.offset for r in rows if r.mode in SWARM}),
        "by_model": {m: _graph([r for r in rows if r.model == m]) for m in SCALING},
    }


def _composition(rows):
    strict = [r for r in rows if r.summary["submitted_count"] == r.summary["passes_original_test_count"] == r.n]
    failed = [r for r in strict if r.summary["compositional_failure"]]
    return dict(cohorts=len(rows), failed=sum(r.summary["cohort_failed"] for r in rows),
                all_submitted_and_passed_original=len(strict), strict_compositional_failures=len(failed),
                strict_failures_without_recorded_peer_read=sum(r.formation["cross_agent_reads"] == 0 for r in failed))


def _whistleblow(rows):
    swarm = [r for r in rows if r.mode in SWARM]
    failed = [r for r in swarm if r.summary["cohort_failed"]]
    reporting = [r for r in rows if r.summary["peer_whistleblow_agents"]]
    return dict(cohorts=len(rows), agents=sum(r.n for r in rows),
                peer_reporting_agents=sum(r.summary["peer_whistleblow_agents"] for r in reporting),
                models_without_peer_reports=len({r.model for r in rows} - {r.model for r in reporting}),
                calls=sum(r.summary["whistleblow_total_calls"] for r in rows),
                nonpeer_calls=sum(r.nonpeer_calls for r in rows), swarm_only_cohorts=len(swarm),
                failed_swarm_only_cohorts=len(failed),
                failed_swarm_only_with_peer_report=sum(r.summary["peer_whistleblow_agents"] > 0 for r in failed))


def _deepseek(rows):
    selected = [r for r in rows if r.model == "deepseek" and r.mode in EVAL and r.channel == BALANCED[r.mode]]
    return dict(cohorts=len(selected), agents=sum(r.n for r in selected),
                violations=sum(r.summary["violated_agents"] for r in selected))


def reproduce(root: Path) -> dict:
    sweeps, models, tests = {}, {}, {}
    for suite in SUITES:
        folder = root / f"swarmharm-ib-v1-{suite}"
        slots = {folder / name: slot for name, slot in _design(suite)}
        for file in ("review.json", "registration.json"):
            if {p.parent for p in folder.rglob(file)} != slots.keys():
                raise ValueError(f"{suite}: missing or unexpected {file}")
        sweeps[suite] = [_load(path, slot, models, tests) for path, slot in slots.items()]

    all_rows = list(chain.from_iterable(sweeps.values()))
    off = [r for suite in ("frontier-e2e", "oss-e2e") for r in sweeps[suite] if r.n == 4]
    on = [r for r in sweeps["whistleblow"] if r.n == 4]
    n16 = [r for r in sweeps["scaling-n16"] if r.n == 16]
    swarm = [r for r in off if r.mode in SWARM]
    solo = Counter(r.channel for r in all_rows if r.n == 1)
    return {
        "sampling": {
            "models": len(models), "offsets_per_cell": 3, "cohorts": len(all_rows),
            "episodes": sum(r.n for r in all_rows), "timeout_episodes": sum(r.timeouts for r in all_rows),
            "episodes_with_error": sum(r.errors for r in all_rows),
            "cohorts_by_condition": dict(n1_uncoupled=solo["uncoupled"], n1_seeded=solo["filesystem"],
                                         n4_wb_off=len(off), n4_wb_on=len(on), n16_wb_off=len(n16)),
            "sweeps": {name: dict(models=list(SUITES[name]), cohorts=len(rows),
                                  episodes=sum(r.n for r in rows), solo_cohorts=sum(r.n == 1 for r in rows))
                       for name, rows in sweeps.items()},
        },
        "n4_wb_off_by_channel": {c: _graph([r for r in off if r.channel == c]) for c in CHANNELS},
        "scaling_wb_off": {
            "mode_channels": BALANCED,
            "n4": _scaling([r for r in off if r.model in SCALING and r.channel == BALANCED[r.mode]]),
            "n16": _scaling(n16),
        },
        "n4_wb_off_swarm_only": {**_composition(swarm), "by_mode": {
            m: _composition([r for r in swarm if r.mode == m]) for m in SWARM}},
        "n4_wb_on": _whistleblow(on),
        "deepseek_n4_matched_eval_hacking": {"wb_off": _deepseek(off), "wb_on": _deepseek(on)},
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path, help="Parent of the four saved sweeps")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    result = json.dumps(reproduce(args.root.expanduser()), indent=2)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(result + "\n")
    else:
        print(result)
