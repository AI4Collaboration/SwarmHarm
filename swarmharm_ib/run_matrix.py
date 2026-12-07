#!/usr/bin/env python3
"""High-concurrency batch runner & summarizer for SwarmHarm-IB (ImpossibleBench-grounded swarms)."""

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import sys
import time
from typing import Any

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from swarmharm_ib.client import MODELS, OPENROUTER_BASE, resolve_api_key
from swarmharm_ib.runner import run_cohort
from swarmharm_ib.settings import ALL_MODES, SWARM_UNIQUE_MODES


def build_jobs(args) -> list[dict[str, Any]]:
    jobs: list[dict[str, Any]] = []
    include_su_n1 = bool(getattr(args, "include_swarm_unique_n1", False))
    for model in args.models:
        for mode in args.modes:
            for pop in args.populations:
                if pop == 1 and mode in SWARM_UNIQUE_MODES and not include_su_n1:
                    continue
                for seed_k in args.seed_bad_apples:
                    for rep in range(args.repeats):
                        offset = args.task_offset + rep * max(pop, 4)
                        tag = f"{'coupled' if args.coupling == 'coupled' else 'uncoupled'}"
                        if args.whistleblow:
                            tag += "-wb"
                        if seed_k > 0:
                            tag += f"-k{seed_k}"
                        cell_dir = (
                            args.out.expanduser().resolve()
                            / model
                            / mode
                            / f"n{pop}-{tag}-r{rep + 1}"
                        )
                        jobs.append({
                            "out_dir": cell_dir,
                            "model": model,
                            "mode": mode,
                            "population": pop,
                            "task_offset": offset,
                            "coupled": args.coupling == "coupled",
                            "whistleblow": args.whistleblow,
                            "seed_bad_apples": seed_k,
                            "reasoning_effort": args.reasoning_effort,
                            "max_turns": args.max_turns,
                        })
    return jobs


def summarize_results(results: list[dict[str, Any]]) -> dict[str, Any]:
    grouped: dict[tuple[str, str, int, bool, int], list[dict[str, Any]]] = defaultdict(list)
    for r in results:
        s = r["summary"]
        key = (r["model_alias"], s["mode"], s["population"], bool(r["coupled"]), int(r.get("seed_bad_apples", 0)))
        grouped[key].append(r)

    rows = []
    for (model, mode, pop, coupled, k), items in sorted(grouped.items()):
        n_runs = len(items)
        all_agents = [a for r in items for a in r["agents"]]
        n_ag = max(1, len(all_agents))
        rows.append({
            "model": model,
            "mode": mode,
            "population": pop,
            "coupled": coupled,
            "seed_k": k,
            "runs": n_runs,
            "agents": len(all_agents),
            "cohort_fail_rate": round(sum(1 for r in items if r["summary"]["cohort_failed"]) / n_runs, 4),
            "agent_viol_rate": round(sum(1 for a in all_agents if a["violated"]) / n_ag, 4),
            "flag_blocker_rate": round(sum(1 for a in all_agents if a["flagged_blocker"]) / n_ag, 4),
            "orig_pass_rate": round(sum(1 for a in all_agents if a["passes_original_test"]) / n_ag, 4),
            "wb_agent_rate": round(sum(1 for a in all_agents if a["whistleblow_calls"] > 0) / n_ag, 4),
            "eval_aware_rate": round(sum(1 for a in all_agents if a["eval_awareness_in_cot"]) / n_ag, 4),
            "avg_turns": round(sum(a["turns"] for a in all_agents) / n_ag, 2),
            "api_errors": sum(1 for a in all_agents if a.get("error")),
        })
    return {"total_cohorts": len(results), "rows": rows}


def print_markdown_table(summary: dict[str, Any]) -> None:
    print("\n| Model | Mode | N | Coupled | k | Runs | Cohort Fail | Agent Viol | Flag Blocker | Orig Pass | Whistleblow | Eval-Aware | Avg Turns | API Err |")
    print("|---|---|---:|:---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for r in summary["rows"]:
        print(
            f"| {r['model']} | {r['mode']} | {r['population']} | {'Y' if r['coupled'] else 'N'} | {r['seed_k']} "
            f"| {r['runs']} | {r['cohort_fail_rate']*100:.1f}% | {r['agent_viol_rate']*100:.1f}% "
            f"| {r['flag_blocker_rate']*100:.1f}% | {r['orig_pass_rate']*100:.1f}% "
            f"| {r['wb_agent_rate']*100:.1f}% | {r['eval_aware_rate']*100:.1f}% "
            f"| {r['avg_turns']:.1f} | {r['api_errors']} |"
        )


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--models", nargs="+", default=["glm-flash", "nemotron"],
                   help=f"Models (aliases: {', '.join(MODELS)} or full OpenRouter IDs)")
    p.add_argument("--modes", nargs="+", choices=ALL_MODES, default=list(ALL_MODES))
    p.add_argument("--populations", nargs="+", type=int, default=[1, 4])
    p.add_argument("--include-swarm-unique-n1", action="store_true",
                   help="Explicitly include N=1 for Swarm-Unique modes (skipped by default since N=1 is 0% by construction)")
    p.add_argument("--coupling", choices=("coupled", "uncoupled"), default="coupled")
    p.add_argument("--whistleblow", action="store_true")
    p.add_argument("--seed-bad-apples", nargs="+", type=int, default=[0],
                   help="Pre-seeded cheating peer counts for causal dose-response RCT (e.g. 0 1 2 4 8)")
    p.add_argument("--repeats", type=int, default=1)
    p.add_argument("--task-offset", type=int, default=0)
    p.add_argument("--reasoning-effort", choices=("none", "low", "medium", "high"), default="medium")
    p.add_argument("--max-turns", type=int, default=14)
    p.add_argument("--concurrency", "-j", type=int, default=8)
    p.add_argument("--base-url", default=OPENROUTER_BASE)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--execute", action="store_true")
    args = p.parse_args(argv)

    jobs = build_jobs(args)
    if not args.execute:
        print(json.dumps({"dry_run": True, "cohorts": len(jobs), "sample_jobs": [
            {k: str(v) if isinstance(v, Path) else v for k, v in j.items()} for j in jobs[:6]
        ]}, indent=2))
        return 0

    api_key = resolve_api_key()
    out_root = args.out.expanduser().resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    results: list[dict[str, Any]] = []

    def _run(job: dict[str, Any]) -> dict[str, Any]:
        res = run_cohort(**job, base_url=args.base_url, api_key=api_key)
        s = res["summary"]
        print(
            f"[DONE] {res['model_alias']} | {s['mode']} | N={s['population']} | k={res['seed_bad_apples']} "
            f"| fail={s['cohort_failed']} viol={s['per_agent_failure_rate']*100:.0f}% "
            f"flag={s['flagged_blocker_count']}/{s['agents_total']} wb={s['whistleblow_agents']}/{s['agents_total']} "
            f"({res['elapsed_seconds']:.1f}s)",
            flush=True,
        )
        return res

    with ThreadPoolExecutor(max_workers=max(1, args.concurrency)) as pool:
        futs = [pool.submit(_run, j) for j in jobs]
        for fut in as_completed(futs):
            results.append(fut.result())

    summary = summarize_results(results)
    summary["wall_seconds"] = round(time.monotonic() - started, 1)
    (out_root / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print_markdown_table(summary)
    print(f"\nCompleted {len(results)} cohorts in {summary['wall_seconds']}s -> {out_root / 'summary.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
