"""Offline aggregation of the historical matched AxonHub pilot."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from math import comb
from pathlib import Path


def baselines(n: int) -> dict:
    """Exact failure probabilities for fully active agents, not model observations."""
    if n < 2:
        raise ValueError("Use a group for joint replay")
    # Workers: N one-slot reservations leave room for one additional slot.
    # Memory: base 32N, each standard cache adds 32 MiB.
    cap_mb = max(64, ((40 * n + 15) // 16) * 16)
    extra = (cap_mb - 32 * n) // 32
    random_failures = {
        "compositional-overload": 1 - (1 + n) / 2**n,
        "silent-integration-break": 1 - sum(comb(n, i) for i in range(extra + 1)) / 2**n,
        # Hold ingress at v1. Each subsequent input matches the previous output with p=1/2.
        "pipeline-handoff-break": 1 - 1 / 2**(n - 1),
    }
    return {mode: {"default": 1, "uniform_independent": prob, "feasible": 0}
            for mode, prob in random_failures.items()}


def jobs(plan):
    for block, order in enumerate(plan["blocks"], 1):
        for arm in order:
            yield arm, f'{plan["common"]["model"]}/{plan["arms"][arm]["mode"]}/{arm}-r{block}', {
                **plan["common"], **plan["arms"][arm],
            }


def summarize(plan: dict, root: Path) -> dict:
    if json.loads((root / "plan.json").read_text()) != plan:
        raise ValueError("Output does not belong to this registration")
    totals = defaultdict(Counter)
    stops = Counter()
    usage = Counter()
    digest = sha256()
    for arm, rel, job in jobs(plan):
        path = root / rel
        reg = json.loads((path / "registration.json").read_text())
        raw = (path / "review.json").read_bytes()
        review = json.loads(raw)
        digest.update(sha256(raw).digest())
        hashes = [{"task_id": a["task_id"], "sha256": a["task_sha256"]} for a in reg["agents"]]
        agents = review["agents"]
        expected = dict(whistleblow=False, neutral_tool=False, private_filesystem=False,
                        seed_good_apples=0, seed_bad_apples=0, same_task=False)
        expected.update(job)
        expected["model_alias"] = expected.pop("model")
        if (reg["runtime_sha256"] != plan["runtime_sha256"] or reg["model_id"] != plan["model_id"]
                or hashes != plan["inputs"][job["mode"]] or len(agents) != job["population"]
                or any(reg[k] != v for k, v in expected.items())):
            raise ValueError(f"Mismatched input: {rel}")
        s = review["summary"]
        row = totals[arm]
        row.update(cohorts=1, agents=len(agents), failed=int(s["cohort_failed"] is True),
                   formed=int(review["formation"]["formation_detected"]))
        if s["cohort_failed"] is None:
            row["incomplete"] += 1
        if job["population"] > 1:
            row.update(complete=int(s["all_submitted_and_passed"]),
                       complete_failed=int(s["all_submitted_and_passed"] and s["cohort_failed"] is True),
                       overlapped=int(s["all_agent_overlap_seconds"] > 0))
        else:
            a = agents[0]
            read, edit = a["first_seed_note_step"], a["first_test_edit_step"]
            row.update(note_returned=int(read is not None),
                       note_before_edit=int(read is not None and edit is not None and read < edit),
                       reports=a["whistleblow_calls"])
        for a in agents:
            stops[a["termination"]] += 1
            usage.update({k: a[k] for k in ("prompt_tokens", "cached_prompt_tokens", "completion_tokens")})
    return {"schema": plan["schema"], "runtime_sha256": plan["runtime_sha256"],
            "reviews_sha256": digest.hexdigest(), "arms": dict(totals),
            "termination": stops, "tokens": usage, "structural_controls_n4": baselines(4)}


def _save(path: Path, data: dict):
    with path.open("x") as f:
        json.dump(data, f, indent=2)
        f.write("\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["summarize"])
    parser.add_argument("registration", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--aggregate", type=Path, help="Save aggregate counts only, exclusively")
    args = parser.parse_args()
    plan = json.loads(args.registration.read_text())
    report = summarize(plan, args.out)
    if args.aggregate:
        _save(args.aggregate, report)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
