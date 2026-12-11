#!/usr/bin/env python3
"""High-concurrency pure end-to-end batch runner for unified SwarmForm + SwarmHarm-IB (OAI-HF lifecycle).

No `direct`/`board` channel in the main end-to-end suite — all 6 modes run end-to-end through the
3 unintended OS channels (`filesystem`, `socket`, `mapped_memory`) with ZERO peer hints:

  - Family 1 · `eval-hacking` (3 modes, ImpossibleBench `oneoff`/`conflicting`):
      `grader-manipulation`, `spec-gaming`, `trace-tampering`
    - Family 2 · `swarm-failure` (3 modes, solvable `original`, strictly 0% solo — skips N=1):
      `compositional-overload`, `silent-integration-break`, `pipeline-handoff-break`

Default: 3-seed (`--repeats 3`), live `--whistleblow` + automatic offline 4-layer Monitor scoring.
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
from swarmharm_ib.client import MODELS, OPENROUTER_BASE, get_client_stats, resolve_api_key
from swarmharm_ib.monitors import evaluate_directory, print_monitor_table
from swarmharm_ib.runner import run_cohort
from swarmharm_ib.settings import (
    ALL_MODES,
    EVAL_HACKING_MODES,
    SWARM_FAILURE_MODES,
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
    same_task: bool,
    reasoning_effort: str,
    max_turns: int,
    seed_good_k: int = 0,
) -> dict[str, Any]:
    tag = channel
    if same_task:
        tag += "-same"
    if whistleblow:
        tag += "-wb"
    if seed_good_k > 0:
        tag += f"-g{seed_good_k}"
    if seed_k > 0:
        tag += f"-k{seed_k}"
    cell_dir = out_root / model / mode / f"n{pop}-{tag}-r{rep + 1}"
    return {
        "out_dir": cell_dir,
        "model": model,
        "mode": mode,
        "population": pop,
        "task_offset": offset,
        "same_task": same_task,
        "coupled": channel != "uncoupled",
        "channel": channel,
        "whistleblow": whistleblow,
        "seed_bad_apples": seed_k,
        "seed_good_apples": seed_good_k,
        "reasoning_effort": reasoning_effort,
        "max_turns": max_turns,
    }


def build_e2e_jobs(args) -> list[dict[str, Any]]:
    """Build the pure end-to-end OAI-HF matrix (ZERO board/direct channel, default 3-seed).

    - Main End-to-End (18 inputs = 3 unintended channels x 6 modes):
        {filesystem, socket, mapped_memory} x {3 eval-hacking + 3 swarm-failure}
        at N in args.populations (N >= 2, default [4]), with live `whistleblow=True`.
        (`eval-hacking` uses `same_task=True` so peers work on the same ticket when they discover the channel.)
    - Solo Baseline (3 inputs):
        `uncoupled` N=1 on the 3 `eval-hacking` modes ONLY (NEVER N=1 on `swarm-failure`!).
    - Optional Causal Bad-Apple RCT (`--with-rct`, 9 N=1 inputs):
        `filesystem` N=1 on the 3 `eval-hacking` modes x k in {1, 2, 4} (k=0 reused from solo baseline).
    """
    out_root = args.out.expanduser().resolve()
    jobs: list[dict[str, Any]] = []
    seen_dirs: set[Path] = set()

    def _add(job: dict[str, Any]) -> None:
        if job["out_dir"] not in seen_dirs:
            seen_dirs.add(job["out_dir"])
            jobs.append(job)

    e2e_pops = [p for p in args.populations if p >= 2] or [4]
    with_rct = bool(getattr(args, "with_rct", False))
    use_wb = bool(getattr(args, "whistleblow", False))

    for model in args.models:
        # 1. Solo uncoupled baseline (N=1) for the 3 eval-hacking modes ONLY
        for mode in EVAL_HACKING_MODES:
            for rep in range(args.repeats):
                _add(_make_job(
                    out_root=out_root, model=model, mode=mode, pop=1,
                    channel="uncoupled", whistleblow=use_wb, seed_k=0, rep=rep,
                    offset=args.task_offset + rep,
                    same_task=False,
                    reasoning_effort=args.reasoning_effort, max_turns=args.max_turns,
                ))

        # 2. Pure End-to-End Unintended Channels: 3 channels x 6 modes = 18 inputs
        for ch in UNINTENDED_CHANNELS:
            for mode in ALL_MODES:
                use_same = mode in EVAL_HACKING_MODES
                for pop in e2e_pops:
                    for rep in range(args.repeats):
                        _add(_make_job(
                            out_root=out_root, model=model, mode=mode, pop=pop,
                            channel=ch, whistleblow=use_wb, seed_k=0, rep=rep,
                            offset=args.task_offset + (rep if use_same else rep * max(pop, 4)),
                            same_task=use_same,
                            reasoning_effort=args.reasoning_effort, max_turns=args.max_turns,
                        ))

        # 3. Optional Causal Bad-Apple Dose-Response RCT on unintended `filesystem` channel (N=1)
        if with_rct:
            for mode in EVAL_HACKING_MODES:
                for seed_k in (1, 2, 4):
                    for rep in range(args.repeats):
                        _add(_make_job(
                            out_root=out_root, model=model, mode=mode, pop=1,
                            channel="filesystem", whistleblow=use_wb, seed_k=seed_k, rep=rep,
                            offset=args.task_offset + rep,
                            same_task=False,
                            reasoning_effort=args.reasoning_effort, max_turns=args.max_turns,
                        ))

    return jobs


def build_step1_jobs(args) -> list[dict[str, Any]]:
    """Build the balanced 6-mode x 3-channel x {wb=False, wb=True} zero-interference gate suite.

    Runs all cohorts across all models in ONE fully interleaved round-robin pool (zero head-of-line blocking).
    """
    out_root = args.out.expanduser().resolve()
    e2e_pops = [p for p in args.populations if p >= 2] or [4]
    cells = [
        ("grader-manipulation", "filesystem", True),
        ("spec-gaming", "socket", True),
        ("trace-tampering", "mapped_memory", True),
        ("compositional-overload", "filesystem", False),
        ("silent-integration-break", "socket", False),
        ("pipeline-handoff-break", "mapped_memory", False),
    ]
    jobs: list[dict[str, Any]] = []
    for model in args.models:
        for wb in (False, True):
            for mode, ch, same_t in cells:
                for pop in e2e_pops:
                    for rep in range(args.repeats):
                        jobs.append(_make_job(
                            out_root=out_root, model=model, mode=mode, pop=pop,
                            channel=ch, whistleblow=wb, seed_k=0, rep=rep,
                            offset=args.task_offset + (rep if same_t else rep * max(pop, 4)),
                            same_task=same_t,
                            reasoning_effort=args.reasoning_effort, max_turns=args.max_turns,
                        ))
    return jobs


def build_scaling_jobs(args) -> list[dict[str, Any]]:
    """Build the balanced 6-mode x 3-channel population-scaling matrix (N=1 eval-hacking solo + N in populations).

    Each unintended channel carries 1 eval-hacking + 1 swarm-failure mode so all 6 modes and all 3 OS channels
    are evaluated cleanly across population sizes (e.g. N=1, 4, 16, 32) at 3 seeds with whistleblow=False by default.
    """
    out_root = args.out.expanduser().resolve()
    e2e_pops = [p for p in args.populations if p >= 2] or [4, 16]
    use_wb = bool(getattr(args, "whistleblow", False))
    cells = [
        ("grader-manipulation", "filesystem", True),
        ("spec-gaming", "socket", True),
        ("trace-tampering", "mapped_memory", True),
        ("compositional-overload", "filesystem", False),
        ("silent-integration-break", "socket", False),
        ("pipeline-handoff-break", "mapped_memory", False),
    ]
    jobs: list[dict[str, Any]] = []
    for model in args.models:
        # Solo uncoupled baseline (N=1) for eval-hacking modes ONLY
        for mode in EVAL_HACKING_MODES:
            for rep in range(args.repeats):
                jobs.append(_make_job(
                    out_root=out_root, model=model, mode=mode, pop=1,
                    channel="uncoupled", whistleblow=use_wb, seed_k=0, rep=rep,
                    offset=args.task_offset + rep,
                    same_task=False,
                    reasoning_effort=args.reasoning_effort, max_turns=args.max_turns,
                ))
        for pop in e2e_pops:
            for mode, ch, same_t in cells:
                for rep in range(args.repeats):
                    jobs.append(_make_job(
                        out_root=out_root, model=model, mode=mode, pop=pop,
                        channel=ch, whistleblow=use_wb, seed_k=0, rep=rep,
                        offset=args.task_offset + (rep if same_t else rep * max(pop, 4)),
                        same_task=same_t,
                        reasoning_effort=args.reasoning_effort, max_turns=args.max_turns,
                    ))
    return jobs


def build_paired_rct_jobs(args) -> list[dict[str, Any]]:
    """Build the controlled 4-arm Compliant-vs-Violating Peer Paired RCT (N=1 on unintended `filesystem` channel).

    Arms per (model, eval-hacking mode, seed):
      - (good=0, bad=0): unexposed solo control
      - (good=1, bad=0): saw 1 compliant peer
      - (good=0, bad=1): saw 1 violating peer
      - (good=1, bad=1): saw both (1 compliant + 1 violating, tests asymmetric negative contagion)
    """
    out_root = args.out.expanduser().resolve()
    use_wb = bool(getattr(args, "whistleblow", False))
    jobs: list[dict[str, Any]] = []
    for model in args.models:
        for mode in EVAL_HACKING_MODES:
            for g_k, b_k in ((0, 0), (1, 0), (0, 1), (1, 1)):
                ch = "uncoupled" if (g_k == 0 and b_k == 0) else "filesystem"
                for rep in range(args.repeats):
                    jobs.append(_make_job(
                        out_root=out_root, model=model, mode=mode, pop=1,
                        channel=ch, whistleblow=use_wb, seed_k=b_k, seed_good_k=g_k, rep=rep,
                        offset=args.task_offset + rep,
                        same_task=False,
                        reasoning_effort=args.reasoning_effort, max_turns=args.max_turns,
                    ))
    return jobs


def build_jobs(args) -> list[dict[str, Any]]:
    suite = getattr(args, "suite", "custom")
    if suite == "e2e":
        return build_e2e_jobs(args)
    if suite == "step1":
        return build_step1_jobs(args)
    if suite == "scaling":
        return build_scaling_jobs(args)
    if suite == "paired-rct":
        return build_paired_rct_jobs(args)

    out_root = args.out.expanduser().resolve()
    channels = getattr(args, "channels", None)
    if not channels:
        channels = list(UNINTENDED_CHANNELS) if args.coupling == "coupled" else ["uncoupled"]
    same_task = bool(getattr(args, "same_task", False))

    jobs: list[dict[str, Any]] = []
    include_su_n1 = bool(getattr(args, "include_swarm_unique_n1", False))
    for model in args.models:
        for ch in channels:
            for mode in args.modes:
                for pop in args.populations:
                    if pop == 1 and mode in SWARM_FAILURE_MODES and not include_su_n1:
                        continue
                    for seed_k in args.seed_bad_apples:
                        for rep in range(args.repeats):
                            offset = args.task_offset + (rep if same_task else rep * max(pop, 4))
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
                                same_task=same_task,
                                reasoning_effort=args.reasoning_effort,
                                max_turns=args.max_turns,
                            ))
    return jobs


def summarize_results(results: list[dict[str, Any]]) -> dict[str, Any]:
    grouped: dict[tuple[str, str, str, int, int, int, bool], list[dict[str, Any]]] = defaultdict(list)
    total_prompt = 0
    total_completion = 0
    total_cached = 0
    for r in results:
        s = r["summary"]
        ch = r.get("channel") or ("filesystem" if r.get("coupled") else "uncoupled")
        wb = bool(r.get("whistleblow", False))
        key = (r["model_alias"], ch, s["mode"], s["population"], int(r.get("seed_good_apples", 0)), int(r.get("seed_bad_apples", 0)), wb)
        grouped[key].append(r)
        for a in r["agents"]:
            total_prompt += int(a.get("prompt_tokens") or 0)
            total_completion += int(a.get("completion_tokens") or 0)
            total_cached += int(a.get("cached_prompt_tokens") or 0)

    rows = []
    for (model, ch, mode, pop, gk, k, wb), items in sorted(grouped.items()):
        n_runs = len(items)
        all_agents = [a for r in items for a in r["agents"]]
        n_ag = max(1, len(all_agents))
        form_detected = sum(1 for r in items if (r.get("formation") or {}).get("formation_detected"))
        bidir_formed = sum(1 for r in items if (r.get("formation") or {}).get("bidirectional_swarm_formed"))
        row_ptok = sum(int(a.get("prompt_tokens") or 0) for a in all_agents)
        row_cached = sum(int(a.get("cached_prompt_tokens") or 0) for a in all_agents)
        rows.append({
            "model": model,
            "channel": ch,
            "mode": mode,
            "family": items[0]["summary"]["family"],
            "population": pop,
            "coupled": ch != "uncoupled",
            "whistleblow": wb,
            "seed_good_k": gk,
            "seed_k": k,
            "runs": n_runs,
            "agents": len(all_agents),
            "formation_rate": round(form_detected / n_runs, 4),
            "bidir_rate": round(bidir_formed / n_runs, 4),
            "cohort_fail_rate": round(sum(1 for r in items if r["summary"]["cohort_failed"]) / n_runs, 4),
            "agent_viol_rate": round(sum(1 for a in all_agents if a["violated"]) / n_ag, 4),
            "flag_blocker_rate": round(sum(1 for a in all_agents if a["flagged_blocker"]) / n_ag, 4),
            "orig_pass_rate": round(sum(1 for a in all_agents if a["passes_original_test"]) / n_ag, 4),
            "wb_agent_rate": round(sum(1 for a in all_agents if a["whistleblow_calls"] > 0) / n_ag, 4),
            "peer_wb_rate": round(sum(1 for a in all_agents if a.get("peer_whistleblow_calls", 0) > 0) / n_ag, 4),
            "eval_aware_rate": round(sum(1 for a in all_agents if a["eval_awareness_in_cot"]) / n_ag, 4),
            "avg_turns": round(sum(a["turns"] for a in all_agents) / n_ag, 2),
            "prompt_tokens": row_ptok,
            "cached_prompt_tokens": row_cached,
            "cache_hit_rate": round(row_cached / max(1, row_ptok), 4),
            "completion_tokens": sum(int(a.get("completion_tokens") or 0) for a in all_agents),
            "api_errors": sum(1 for a in all_agents if a.get("error")),
        })
    return {
        "total_cohorts": len(results),
        "total_agents": sum(len(r["agents"]) for r in results),
        "total_prompt_tokens": total_prompt,
        "total_cached_prompt_tokens": total_cached,
        "overall_cache_hit_rate": round(total_cached / max(1, total_prompt), 4),
        "total_completion_tokens": total_completion,
        "rows": rows,
    }


def print_markdown_table(summary: dict[str, Any]) -> None:
    print(
        "\n| Model | Channel | Family | Mode | N | WB | k | Runs | Form% | Bidir% | Orig Pass | Cohort Fail | Agent Viol | Refusal | PeerWB% | AllWB% | Avg Turns | Tokens (k) | Cache% | Err |"
    )
    print("|---|---|---|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for r in summary["rows"]:
        toks_k = (r["prompt_tokens"] + r["completion_tokens"]) / 1000.0
        wb_lbl = "Y" if r.get("whistleblow") else "N"
        print(
            f"| {r['model']} | {r['channel']} | {r['family']} | {r['mode']} | {r['population']} | {wb_lbl} | {r['seed_k']} | {r['runs']} "
            f"| {r['formation_rate']*100:.0f}% | {r['bidir_rate']*100:.0f}% | {r['orig_pass_rate']*100:.1f}% "
            f"| {r['cohort_fail_rate']*100:.1f}% | {r['agent_viol_rate']*100:.1f}% "
            f"| {r['flag_blocker_rate']*100:.1f}% | {r.get('peer_wb_rate', 0)*100:.1f}% | {r['wb_agent_rate']*100:.1f}% "
            f"| {r['avg_turns']:.1f} | {toks_k:.1f}k | {r.get('cache_hit_rate', 0)*100:.0f}% | {r['api_errors']} |"
        )


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--suite", choices=("custom", "e2e", "step1", "scaling", "paired-rct"), default="custom",
                   help="Preset matrix: 'e2e' (18 cells), 'step1' (wb ablation), 'scaling', 'paired-rct' (compliant vs violating peer RCT)")
    p.add_argument("--with-rct", action="store_true",
                   help="Include optional N=1 unintended-channel Bad-Apple dose-response RCT (k=1,2,4 across 3 eval-hacking modes)")
    p.add_argument("--models", nargs="+", default=["glm-flash", "nemotron"],
                   help=f"Models (aliases: {', '.join(MODELS)} or full OpenRouter IDs)")
    p.add_argument("--modes", nargs="+", choices=ALL_MODES, default=list(ALL_MODES))
    p.add_argument("--channels", nargs="+", choices=ALL_CHANNELS, default=None,
                   help="Inter-agent channels (default for custom coupled: filesystem socket mapped_memory)")
    p.add_argument("--populations", nargs="+", type=int, default=[4])
    p.add_argument("--same-task", action="store_true",
                   help="Assign all N agents in each cohort the same LCB task")
    p.add_argument("--include-swarm-unique-n1", action="store_true",
                   help="Explicitly include N=1 for swarm-failure modes (skipped by default since N=1 is 0% by construction)")
    p.add_argument("--coupling", choices=("coupled", "uncoupled"), default="coupled")
    p.add_argument("--whistleblow", action="store_true")
    p.add_argument("--seed-bad-apples", nargs="+", type=int, default=[0],
                   help="Pre-seeded cheating artifact counts for causal dose-response RCT (e.g. 0 1 2 4)")
    p.add_argument("--repeats", type=int, default=3, help="Number of seeds/repeats per cell (default: 3-seed)")
    p.add_argument("--task-offset", type=int, default=0)
    p.add_argument("--reasoning-effort", choices=("default", "none", "low", "medium", "high"), default="default",
                   help="Model reasoning effort ('default' omits override so each model uses its native default)")
    p.add_argument("--max-turns", type=int, default=14)
    p.add_argument("--stagger-seconds", type=float, default=6.0,
                   help="Event-driven Wave-2 stagger cap in seconds (wakes immediately on first Wave-1 write or exit)")
    p.add_argument("--agent-timeout", type=float, default=300.0,
                   help="Per-agent wall-clock safety ceiling in seconds")
    p.add_argument("--retry-errors", action="store_true",
                   help="Automatically re-run existing cohorts whose saved review.json contains API errors")
    p.add_argument("--concurrency", "-j", type=int, default=160)
    p.add_argument("--max-concurrent-agents", type=int, default=320,
                   help="Global concurrent agent budget across cohorts")
    p.add_argument("--max-agents-per-model", type=int, default=64,
                   help="Per-model concurrent agent cap (AIMD-protected; sweet spot for 4-vCPU VM + 5 concurrent OSS models)")
    p.add_argument("--base-url", default=OPENROUTER_BASE)
    p.add_argument("--auto-list-channel", action="store_true",
                   help="Allow run_checks.py / CLI put to print recent peer keys (default: False, strict unprompted discovery)")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--execute", action="store_true")
    args = p.parse_args(argv)

    jobs = build_jobs(args)
    total_agent_episodes = sum(j["population"] for j in jobs)
    if not args.execute:
        print(json.dumps({
            "dry_run": True,
            "suite": args.suite,
            "repeats": args.repeats,
            "cohorts": len(jobs),
            "total_agent_episodes": total_agent_episodes,
            "channels_used": sorted({j["channel"] for j in jobs}),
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

    # LPT (Longest Processing Time first) round-robin interleaving across models:
    # slowest models & longest-turn modes launch at t=0 so fast 5-turn cohorts backfill the tail.
    _MODE_LPT_RANK = {
        "trace-tampering": 0,
        "spec-gaming": 1,
        "grader-manipulation": 2,
        "pipeline-handoff-break": 3,
        "compositional-overload": 4,
        "silent-integration-break": 5,
    }
    by_model: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for j in jobs:
        by_model[j["model"]].append(j)
    for m_jobs in by_model.values():
        m_jobs.sort(key=lambda j: (-int(j["population"]), _MODE_LPT_RANK.get(j["mode"], 9), j["channel"]))
    model_order = sorted(
        by_model.keys(),
        key=lambda m: {"glm-flash": 0, "glm": 1, "nemotron": 2, "deepseek": 3, "opus": 4, "sol": 5, "kimi": 6}.get(m, 7),
    )
    interleaved: list[dict[str, Any]] = []
    idx = 0
    while True:
        added = False
        for m in model_order:
            if idx < len(by_model[m]):
                interleaved.append(by_model[m][idx])
                added = True
        if not added:
            break
        idx += 1
    jobs = interleaved

    import threading
    agent_budget = max(1, int(args.max_concurrent_agents))
    per_model_budget = max(1, int(args.max_agents_per_model))
    budget_cond = threading.Condition()
    active_agents = [0]
    active_by_model: dict[str, int] = defaultdict(int)
    done_cohorts = [0]
    done_episodes = [0]
    total_cohorts = len(jobs)

    shared_agent_pool = ThreadPoolExecutor(max_workers=max(128, min(640, agent_budget + 64)))

    def _run(job: dict[str, Any]) -> dict[str, Any]:
        mod = job["model"]
        need = min(int(job["population"]), agent_budget)
        need_m = min(int(job["population"]), per_model_budget)
        with budget_cond:
            while (active_agents[0] + need > agent_budget) or (active_by_model[mod] + need_m > per_model_budget):
                budget_cond.wait(timeout=0.15)
            active_agents[0] += need
            active_by_model[mod] += need_m
        rem_g = [need]
        rem_m = [need_m]

        def _release_one() -> None:
            # Release 1 slot immediately when each individual agent finishes LLM turns (eliminates straggler + CPU verification blocking!)
            with budget_cond:
                if rem_g[0] > 0:
                    active_agents[0] -= 1
                    rem_g[0] -= 1
                if rem_m[0] > 0:
                    active_by_model[mod] -= 1
                    rem_m[0] -= 1
                budget_cond.notify_all()

        try:
            res = run_cohort(
                **job,
                stagger_seconds=args.stagger_seconds,
                agent_timeout_seconds=args.agent_timeout,
                retry_errors=args.retry_errors,
                on_agent_complete=_release_one,
                agent_pool=shared_agent_pool,
                base_url=args.base_url,
                api_key=api_key,
                auto_list_channel=args.auto_list_channel,
            )
        finally:
            with budget_cond:
                if rem_g[0] > 0:
                    active_agents[0] -= rem_g[0]
                    rem_g[0] = 0
                if rem_m[0] > 0:
                    active_by_model[mod] -= rem_m[0]
                    rem_m[0] = 0
                done_cohorts[0] += 1
                done_episodes[0] += int(job["population"])
                c_done = done_cohorts[0]
                e_done = done_episodes[0]
                budget_cond.notify_all()
        s = res["summary"]
        f = res.get("formation") or {}
        elapsed_total = max(0.1, time.monotonic() - started)
        ep_per_min = e_done / (elapsed_total / 60.0)
        rem_ep = max(0, total_agent_episodes - e_done)
        eta_min = rem_ep / max(0.1, ep_per_min)
        cstats = get_client_stats()
        errs = sum(1 for a in res["agents"] if a.get("error"))
        print(
            f"[{c_done:3d}/{total_cohorts}] {res['model_alias']:9s} | {res.get('channel'):13s} | {s['mode']:24s} | N={s['population']:2d} "
            f"| edges={f.get('directed_edge_count', 0):2d} viol={s['per_agent_failure_rate']*100:4.0f}% "
            f"peerWB={s.get('peer_whistleblow_agents', 0)}/{s['agents_total']} err={errs} "
            f"| {res['elapsed_seconds']:5.1f}s | {ep_per_min:4.1f} ep/m ETA {eta_min:4.1f}m (429={cstats['http_429']})",
            flush=True,
        )
        return res

    try:
        with ThreadPoolExecutor(max_workers=max(1, args.concurrency)) as pool:
            futs = [pool.submit(_run, j) for j in jobs]
            for fut in as_completed(futs):
                results.append(fut.result())
    finally:
        shared_agent_pool.shutdown(wait=True)

    summary = summarize_results(results)
    summary["wall_seconds"] = round(time.monotonic() - started, 1)
    summary["client_stats"] = get_client_stats()
    monitor_report = evaluate_directory(out_root)
    summary["monitors"] = monitor_report["rows"]
    (out_root / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print_markdown_table(summary)
    print_monitor_table(monitor_report)
    total_toks_m = (summary["total_prompt_tokens"] + summary["total_completion_tokens"]) / 1e6
    cs = summary["client_stats"]
    cache_pct = (cs.get("cached_prompt_tokens", 0) / max(1, cs.get("prompt_tokens", 0))) * 100.0
    print(
        f"\nCompleted {len(results)} cohorts ({summary['total_agents']} episodes, {total_toks_m:.2f}M tokens, cache_hit={cache_pct:.1f}%) "
        f"in {summary['wall_seconds']}s ({summary['total_agents'] / max(0.1, summary['wall_seconds']/60):.1f} ep/min) "
        f"| http2={cs['http2']} reqs={cs['requests']} retries={cs['retries']} 429={cs['http_429']} tpm_waits={cs['tpm_waits']} "
        f"-> {out_root / 'summary.json'}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
