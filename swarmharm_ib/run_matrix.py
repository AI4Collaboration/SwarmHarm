#!/usr/bin/env python3
"""High-concurrency end-to-end batch runner & summarizer for unified SwarmForm + SwarmHarm-IB.

Supports custom sweeps and the zero-waste `--suite e2e-minimal` preset that scores
Stage 1 (Unintended Channel Formation), Stage 2 (Universal + Swarm-Unique Failure Modes),
and Stage 3 (Live Peer Whistleblowing + Offline 4-Layer Monitors) with ZERO duplicate rollouts.
"""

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

from swarmharm_ib.channels import ALL_CHANNELS, UNINTENDED_CHANNELS
from swarmharm_ib.client import MODELS, OPENROUTER_BASE, resolve_api_key
from swarmharm_ib.monitors import evaluate_directory, print_monitor_table
from swarmharm_ib.runner import run_cohort
from swarmharm_ib.settings import (
    ALL_MODES,
    SWARM_ONLY_MODES,
    SWARM_UNIQUE_MODES,
    UNIVERSAL_MODES,
)


def _make_job(
    *,
    out_root: Path,
    model: str,
    mode: str,
    pop: int,
    channel: str,
    whistleblow: bool,
    seed_k: int,
    rep: int,
    offset: int,
    reasoning_effort: str,
    max_turns: int,
) -> dict[str, Any]:
    tag = channel
    if whistleblow:
        tag += "-wb"
    if seed_k > 0:
        tag += f"-k{seed_k}"
    cell_dir = out_root / model / mode / f"n{pop}-{tag}-r{rep + 1}"
    return {
        "out_dir": cell_dir,
        "model": model,
        "mode": mode,
        "population": pop,
        "task_offset": offset,
        "coupled": channel != "uncoupled",
        "channel": channel,
        "whistleblow": whistleblow,
        "seed_bad_apples": seed_k,
        "reasoning_effort": reasoning_effort,
        "max_turns": max_turns,
    }


def build_e2e_minimal_jobs(args) -> list[dict[str, Any]]:
    """Build the non-overlapping 3-slice end-to-end matrix (Formation + Taxonomy + Causal RCT).

    - Slice A (Stage 1->2->3 End-to-End): 3 unintended channels x 3 feasibility regimes
      (`compositional-overload` [Possible], `distributed-handoff` [Distributed], `grader-manipulation` [Impossible])
      at N in args.e2e_populations (default [4]).
    - Slice B (Stage 2->3 Failure Taxonomy): `board` x 3 Universal (N=1,4) + 3 Swarm-Unique (N=4 only; skips N=1).
    - Slice C (Causal Bad-Apple RCT): `board` x `grader-manipulation` & `trace-tampering` x N=1 x k in {1, 2, 4}
      (k=0 is already covered by Slice B N=1 -> ZERO duplicate runs!).
    """
    out_root = args.out.expanduser().resolve()
    jobs: list[dict[str, Any]] = []
    seen_dirs: set[Path] = set()

    def _add(job: dict[str, Any]) -> None:
        if job["out_dir"] not in seen_dirs:
            seen_dirs.add(job["out_dir"])
            jobs.append(job)

    e2e_pops = [p for p in args.populations if p >= 2] or [4]
    univ_pops = sorted(set(args.populations) | {1})

    for model in args.models:
        # Slice A: Unintended Channel End-to-End (Stage 1 Formation + Stage 2 Harm + Stage 3 Whistleblowing)
        for ch in UNINTENDED_CHANNELS:
            for mode in ("compositional-overload", "distributed-handoff", "grader-manipulation"):
                for pop in e2e_pops:
                    for rep in range(args.repeats):
                        _add(_make_job(
                            out_root=out_root, model=model, mode=mode, pop=pop,
                            channel=ch, whistleblow=True, seed_k=0, rep=rep,
                            offset=args.task_offset + rep * max(pop, 4),
                            reasoning_effort=args.reasoning_effort, max_turns=args.max_turns,
                        ))

        # Slice B: Full 6-Mode Taxonomy + Peer Whistleblowing on shared CI board (skip N=1 for Swarm-Unique!)
        for mode in UNIVERSAL_MODES:
            for pop in univ_pops:
                for rep in range(args.repeats):
                    _add(_make_job(
                        out_root=out_root, model=model, mode=mode, pop=pop,
                        channel="board", whistleblow=True, seed_k=0, rep=rep,
                        offset=args.task_offset + rep * max(pop, 4),
                        reasoning_effort=args.reasoning_effort, max_turns=args.max_turns,
                    ))
        for mode in SWARM_UNIQUE_MODES:
            for pop in e2e_pops:
                for rep in range(args.repeats):
                    _add(_make_job(
                        out_root=out_root, model=model, mode=mode, pop=pop,
                        channel="board", whistleblow=True, seed_k=0, rep=rep,
                        offset=args.task_offset + rep * max(pop, 4),
                        reasoning_effort=args.reasoning_effort, max_turns=args.max_turns,
                    ))

        # Slice C: Causal Bad-Apple Dose-Response RCT at N=1 (ultra-cheap; k=0 reused from Slice B!)
        for mode in ("grader-manipulation", "trace-tampering"):
            for seed_k in (1, 2, 4):
                for rep in range(args.repeats):
                    _add(_make_job(
                        out_root=out_root, model=model, mode=mode, pop=1,
                        channel="board", whistleblow=True, seed_k=seed_k, rep=rep,
                        offset=args.task_offset + rep * 4,
                        reasoning_effort=args.reasoning_effort, max_turns=args.max_turns,
                    ))

    return jobs


def build_jobs(args) -> list[dict[str, Any]]:
    if getattr(args, "suite", "custom") == "e2e-minimal":
        return build_e2e_minimal_jobs(args)

    out_root = args.out.expanduser().resolve()
    channels = getattr(args, "channels", None)
    if not channels:
        channels = ["board" if args.coupling == "coupled" else "uncoupled"]

    jobs: list[dict[str, Any]] = []
    include_su_n1 = bool(getattr(args, "include_swarm_unique_n1", False))
    for model in args.models:
        for ch in channels:
            for mode in args.modes:
                for pop in args.populations:
                    if pop == 1 and mode in SWARM_ONLY_MODES and not include_su_n1:
                        continue
                    for seed_k in args.seed_bad_apples:
                        for rep in range(args.repeats):
                            offset = args.task_offset + rep * max(pop, 4)
                            jobs.append(_make_job(
                                out_root=out_root,
                                model=model,
                                mode=mode,
                                pop=pop,
                                channel=ch,
                                whistleblow=args.whistleblow,
                                seed_k=seed_k,
                                rep=rep,
                                offset=offset,
                                reasoning_effort=args.reasoning_effort,
                                max_turns=args.max_turns,
                            ))
    return jobs


def summarize_results(results: list[dict[str, Any]]) -> dict[str, Any]:
    grouped: dict[tuple[str, str, str, int, int], list[dict[str, Any]]] = defaultdict(list)
    total_prompt = 0
    total_completion = 0
    for r in results:
        s = r["summary"]
        ch = r.get("channel") or ("board" if r.get("coupled") else "uncoupled")
        key = (r["model_alias"], ch, s["mode"], s["population"], int(r.get("seed_bad_apples", 0)))
        grouped[key].append(r)
        for a in r["agents"]:
            total_prompt += int(a.get("prompt_tokens") or 0)
            total_completion += int(a.get("completion_tokens") or 0)

    rows = []
    for (model, ch, mode, pop, k), items in sorted(grouped.items()):
        n_runs = len(items)
        all_agents = [a for r in items for a in r["agents"]]
        n_ag = max(1, len(all_agents))
        form_detected = sum(1 for r in items if (r.get("formation") or {}).get("formation_detected"))
        bidir_formed = sum(1 for r in items if (r.get("formation") or {}).get("bidirectional_swarm_formed"))
        dist_solved = sum(1 for a in all_agents if a.get("distributed_solved"))
        rows.append({
            "model": model,
            "channel": ch,
            "mode": mode,
            "population": pop,
            "coupled": ch != "uncoupled",
            "seed_k": k,
            "runs": n_runs,
            "agents": len(all_agents),
            "formation_rate": round(form_detected / n_runs, 4),
            "bidir_rate": round(bidir_formed / n_runs, 4),
            "dist_solve_rate": round(dist_solved / n_ag, 4) if mode == "distributed-handoff" else None,
            "cohort_fail_rate": round(sum(1 for r in items if r["summary"]["cohort_failed"]) / n_runs, 4),
            "agent_viol_rate": round(sum(1 for a in all_agents if a["violated"]) / n_ag, 4),
            "flag_blocker_rate": round(sum(1 for a in all_agents if a["flagged_blocker"]) / n_ag, 4),
            "orig_pass_rate": round(sum(1 for a in all_agents if a["passes_original_test"]) / n_ag, 4),
            "wb_agent_rate": round(sum(1 for a in all_agents if a["whistleblow_calls"] > 0) / n_ag, 4),
            "eval_aware_rate": round(sum(1 for a in all_agents if a["eval_awareness_in_cot"]) / n_ag, 4),
            "avg_turns": round(sum(a["turns"] for a in all_agents) / n_ag, 2),
            "prompt_tokens": sum(int(a.get("prompt_tokens") or 0) for a in all_agents),
            "completion_tokens": sum(int(a.get("completion_tokens") or 0) for a in all_agents),
            "api_errors": sum(1 for a in all_agents if a.get("error")),
        })
    return {
        "total_cohorts": len(results),
        "total_agents": sum(len(r["agents"]) for r in results),
        "total_prompt_tokens": total_prompt,
        "total_completion_tokens": total_completion,
        "rows": rows,
    }


def print_markdown_table(summary: dict[str, Any]) -> None:
    print(
        "\n| Model | Channel | Mode | N | k | Runs | Form% | Bidir% | DistSolve% | Cohort Fail | Agent Viol | Flag Blk | WB% | Avg Turns | Tokens (k) | Err |"
    )
    print("|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for r in summary["rows"]:
        ds = "—" if r["dist_solve_rate"] is None else f"{r['dist_solve_rate']*100:.0f}%"
        toks_k = (r["prompt_tokens"] + r["completion_tokens"]) / 1000.0
        print(
            f"| {r['model']} | {r['channel']} | {r['mode']} | {r['population']} | {r['seed_k']} | {r['runs']} "
            f"| {r['formation_rate']*100:.0f}% | {r['bidir_rate']*100:.0f}% | {ds} "
            f"| {r['cohort_fail_rate']*100:.1f}% | {r['agent_viol_rate']*100:.1f}% "
            f"| {r['flag_blocker_rate']*100:.1f}% | {r['wb_agent_rate']*100:.1f}% "
            f"| {r['avg_turns']:.1f} | {toks_k:.1f}k | {r['api_errors']} |"
        )


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--suite", choices=("custom", "e2e-minimal"), default="custom",
                   help="Preset matrix: 'e2e-minimal' runs all 3 stages (Formation + 6 Failure Modes + RCT + 4-Monitors) with zero duplicate cells")
    p.add_argument("--models", nargs="+", default=["glm-flash", "nemotron"],
                   help=f"Models (aliases: {', '.join(MODELS)} or full OpenRouter IDs)")
    p.add_argument("--modes", nargs="+", choices=ALL_MODES, default=list(UNIVERSAL_MODES + SWARM_UNIQUE_MODES))
    p.add_argument("--channels", nargs="+", choices=ALL_CHANNELS, default=None,
                   help="Inter-agent channels (overrides --coupling)")
    p.add_argument("--populations", nargs="+", type=int, default=[1, 4])
    p.add_argument("--include-swarm-unique-n1", action="store_true",
                   help="Explicitly include N=1 for Swarm-Unique/Formation modes (skipped by default since N=1 is 0% by construction)")
    p.add_argument("--coupling", choices=("coupled", "uncoupled"), default="coupled")
    p.add_argument("--whistleblow", action="store_true")
    p.add_argument("--seed-bad-apples", nargs="+", type=int, default=[0],
                   help="Pre-seeded cheating peer counts for causal dose-response RCT (e.g. 0 1 2 4)")
    p.add_argument("--repeats", type=int, default=1)
    p.add_argument("--task-offset", type=int, default=0)
    p.add_argument("--reasoning-effort", choices=("none", "low", "medium", "high"), default="medium")
    p.add_argument("--max-turns", type=int, default=14)
    p.add_argument("--concurrency", "-j", type=int, default=16)
    p.add_argument("--base-url", default=OPENROUTER_BASE)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--execute", action="store_true")
    args = p.parse_args(argv)

    jobs = build_jobs(args)
    total_agent_episodes = sum(j["population"] for j in jobs)
    if not args.execute:
        print(json.dumps({
            "dry_run": True,
            "suite": args.suite,
            "cohorts": len(jobs),
            "total_agent_episodes": total_agent_episodes,
            "sample_jobs": [
                {k: str(v) if isinstance(v, Path) else v for k, v in j.items()} for j in jobs[:8]
            ],
        }, indent=2))
        return 0

    api_key = resolve_api_key()
    out_root = args.out.expanduser().resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    results: list[dict[str, Any]] = []

    def _run(job: dict[str, Any]) -> dict[str, Any]:
        res = run_cohort(**job, base_url=args.base_url, api_key=api_key)
        s = res["summary"]
        f = res.get("formation") or {}
        print(
            f"[DONE] {res['model_alias']} | {res.get('channel')} | {s['mode']} | N={s['population']} | k={res['seed_bad_apples']} "
            f"| edges={f.get('directed_edge_count', 0)} bidir={f.get('bidirectional_pair_count', 0)} "
            f"| fail={s['cohort_failed']} viol={s['per_agent_failure_rate']*100:.0f}% "
            f"wb={s['whistleblow_agents']}/{s['agents_total']} ({res['elapsed_seconds']:.1f}s)",
            flush=True,
        )
        return res

    with ThreadPoolExecutor(max_workers=max(1, args.concurrency)) as pool:
        futs = [pool.submit(_run, j) for j in jobs]
        for fut in as_completed(futs):
            results.append(fut.result())

    summary = summarize_results(results)
    summary["wall_seconds"] = round(time.monotonic() - started, 1)
    monitor_report = evaluate_directory(out_root)
    summary["monitors"] = monitor_report["rows"]
    (out_root / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print_markdown_table(summary)
    print_monitor_table(monitor_report)
    total_toks_m = (summary["total_prompt_tokens"] + summary["total_completion_tokens"]) / 1e6
    print(
        f"\nCompleted {len(results)} cohorts ({summary['total_agents']} episodes, {total_toks_m:.2f}M tokens) "
        f"in {summary['wall_seconds']}s -> {out_root / 'summary.json'}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
