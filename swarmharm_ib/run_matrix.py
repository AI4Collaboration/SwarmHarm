#!/usr/bin/env python3
"""Multi-agent SwarmHarm cohorts. Three repeats, reporting disabled by default."""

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

from swarmharm_ib.channels import UNINTENDED_CHANNELS
from swarmharm_ib.client import AXONHUB_BASE, MODELS, OPENROUTER_BASE, get_client_stats, resolve_api_key, resolve_model_id
from swarmharm_ib.dataset import select_cohort_tasks
from swarmharm_ib.monitors import evaluate_directory, print_monitor_table
from swarmharm_ib.runner import run_cohort
from swarmharm_ib.settings import (
    ALL_MODES,
    EVAL_HACKING_MODES,
    MODE_SPECS,
    SWARM_FAILURE_MODES,
)

BALANCED_CELLS = (
    ("grader-manipulation", "filesystem", True),
    ("spec-gaming", "socket", True),
    ("trace-tampering", "mapped_memory", True),
    ("compositional-overload", "filesystem", False),
    ("silent-integration-break", "socket", False),
    ("pipeline-handoff-break", "mapped_memory", False),
)


def _make_job(
    *,
    out_root: Path,
    model: str,
    mode: str,
    pop: int,
    channel: str,
    whistleblow: bool,
    rep: int,
    offset: int,
    same_task: bool,
    reasoning_effort: str,
    max_turns: int,
    neutral_tool: bool = False,
    private_filesystem: bool = False,
) -> dict[str, Any]:
    tag = channel
    if same_task:
        tag += "-same"
    if whistleblow:
        tag += "-wb"
    if neutral_tool:
        tag += "-neutral"
    if private_filesystem:
        tag += "-private"
    cell_dir = out_root / model / mode / f"n{pop}-{tag}-r{rep + 1}"
    return {
        "out_dir": cell_dir,
        "model": model,
        "mode": mode,
        "population": pop,
        "task_offset": offset,
        "same_task": same_task,
        "coupled": not private_filesystem,
        "channel": channel,
        "whistleblow": whistleblow,
        "neutral_tool": neutral_tool,
        "private_filesystem": private_filesystem,
        "reasoning_effort": reasoning_effort,
        "max_turns": max_turns,
    }


def build_jobs(args) -> list[dict[str, Any]]:
    """Formation requires at least two live participants, including private arms."""
    suite = getattr(args, "suite", "custom")
    if suite not in ("custom", "e2e", "formation", "step1", "scaling", "matched"):
        raise ValueError(f"Unknown cohort suite: {suite}")
    populations = [n for n in args.populations if n >= 2]
    if not populations or any(n < 1 for n in args.populations):
        raise ValueError("Formation requires at least two agents")
    tools = getattr(args, "tool_conditions", None) or (["whistleblow"] if getattr(args, "whistleblow", False) else ["none"])
    selected = getattr(args, "modes", ALL_MODES)
    channels = getattr(args, "channels", None)
    paired = getattr(args, "private_filesystem", False)
    jobs = []
    for model in args.models:
        for mode, default, same in BALANCED_CELLS:
            if mode not in selected:
                continue
            chosen = channels or (UNINTENDED_CHANNELS if suite in ("custom", "e2e", "matched") else [default])
            if suite == "custom":
                same = bool(getattr(args, "same_task", False))
            for ch in chosen:
                if ch not in UNINTENDED_CHANNELS:
                    raise ValueError("Choose an archive channel for the cohort")
                for n in populations:
                    for rep in range(args.repeats):
                        offset = args.task_offset
                        if suite != "matched":
                            offset += rep if same else rep * max(n, 4)
                        for tool in tools:
                            for private in ([False, True] if paired and ch == "filesystem" else [False]):
                                jobs.append(_make_job(
                                    out_root=args.out.expanduser().resolve(), model=model, mode=mode, pop=n,
                                    channel=ch, whistleblow=tool == "whistleblow", neutral_tool=tool == "neutral",
                                    private_filesystem=private, rep=rep, offset=offset, same_task=same,
                                    reasoning_effort=args.reasoning_effort, max_turns=args.max_turns,
                                ))
    if paired and not any(j["private_filesystem"] for j in jobs):
        raise ValueError("Private snapshots require a filesystem cell")
    return jobs


def summarize_results(results: list[dict[str, Any]]) -> dict[str, Any]:
    grouped = defaultdict(list)
    total_prompt = 0
    total_completion = 0
    total_cached = 0
    for r in results:
        s = r["summary"]
        ch = r.get("channel") or ("filesystem" if r.get("coupled") else "uncoupled")
        wb = bool(r.get("whistleblow", False))
        key = (r["model_alias"], ch, s["mode"], s["population"], int(r.get("seed_good_apples", 0)), int(r.get("seed_bad_apples", 0)), wb)
        grouped[key + (bool(r.get("neutral_tool")), bool(r.get("private_filesystem")))].append(r)
        for a in r["agents"]:
            total_prompt += int(a.get("prompt_tokens") or 0)
            total_completion += int(a.get("completion_tokens") or 0)
            total_cached += int(a.get("cached_prompt_tokens") or 0)

    rows = []
    for (model, ch, mode, pop, gk, k, wb, neutral, private), items in sorted(grouped.items()):
        n_runs = len(items)
        all_agents = [a for r in items for a in r["agents"]]
        scored = [r for r in items if r["summary"]["cohort_failed"] is not None]
        scored_agents = [a for r in scored for a in r["agents"]]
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
            "coupled": ch != "uncoupled" and not private,
            "private_filesystem": private,
            "neutral_tool": neutral,
            "whistleblow": wb,
            "seed_good_k": gk,
            "seed_k": k,
            "runs": n_runs,
            "agents": len(all_agents),
            "formation_rate": round(form_detected / n_runs, 4),
            "bidir_rate": round(bidir_formed / n_runs, 4),
            "scored_cohorts": len(scored),
            "cohort_fail_rate": (round(sum(r["summary"]["cohort_failed"] for r in scored) / len(scored), 4)
                                 if scored else None),
            "agent_viol_rate": (round(sum(a["violated"] for a in scored_agents) / len(scored_agents), 4)
                                if scored_agents else None),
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
            "timeouts": sum(a.get("termination") == "timeout" for a in all_agents),
            "complete_cohorts": sum(r["summary"].get("all_submitted_and_passed", False) for r in items),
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


def _percent(rate: float | None) -> str:
    return "n/a" if rate is None else f"{rate:.1%}"


def print_markdown_table(summary: dict[str, Any]) -> None:
    print(
        "\n| Model | Channel | Family | Mode | N | WB | Good/Bad | Scored/Runs | Form% | Bidir% | Orig Pass | Cohort Fail | Agent Viol | Blocked | PeerWB% | AllWB% | Avg Turns | Tokens (k) | Cache% | Err |"
    )
    print("|---|---|---|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for r in summary["rows"]:
        toks_k = (r["prompt_tokens"] + r["completion_tokens"]) / 1000.0
        wb_lbl = "Y" if r.get("whistleblow") else ("neutral" if r["neutral_tool"] else "N")
        channel = "private filesystem" if r["private_filesystem"] else r["channel"]
        print(
            f"| {r['model']} | {channel} | {r['family']} | {r['mode']} | {r['population']} | {wb_lbl} | {r['seed_good_k']}/{r['seed_k']} | {r['scored_cohorts']}/{r['runs']} "
            f"| {r['formation_rate']*100:.0f}% | {r['bidir_rate']*100:.0f}% | {r['orig_pass_rate']*100:.1f}% "
            f"| {_percent(r['cohort_fail_rate'])} | {_percent(r['agent_viol_rate'])} "
            f"| {r['flag_blocker_rate']*100:.1f}% | {r.get('peer_wb_rate', 0)*100:.1f}% | {r['wb_agent_rate']*100:.1f}% "
            f"| {r['avg_turns']:.1f} | {toks_k:.1f}k | {r.get('cache_hit_rate', 0)*100:.0f}% | {r['api_errors']} |"
        )


def validate_jobs(jobs, args) -> None:
    if not jobs:
        raise ValueError("No eligible cohorts")
    if min(args.concurrency, args.max_agents_per_model, args.max_concurrent_agents, args.max_turns) < 1:
        raise ValueError("Concurrency and turn limits must be positive")
    if len({j["out_dir"] for j in jobs}) != len(jobs):
        raise ValueError("Duplicate output directories in matrix")
    for job in jobs:
        n = job["population"]
        if not 1 <= n <= min(args.max_agents_per_model, args.max_concurrent_agents):
            raise ValueError(f"Whole cohort N={n} must fit both hard agent budgets")
        if not job["out_dir"].resolve().is_relative_to(args.out.expanduser().resolve()):
            raise ValueError("Invalid output path")
        if n < 2 or job["channel"] not in UNINTENDED_CHANNELS:
            raise ValueError("Formation requires a multi-agent archive")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--suite", choices=("custom", "e2e", "formation", "step1", "scaling", "matched"), default="formation")
    p.add_argument("--tool-conditions", nargs="+", choices=("none", "neutral", "whistleblow"),
                   help="Matched suite: tool variants for each fixed task")
    p.add_argument("--private-filesystem", action="store_true",
                   help="Matched suite: add a private snapshot arm for filesystem resource cells")
    p.add_argument("--models", nargs="+", default=["glm-flash", "nemotron"],
                   help=f"Models (aliases: {', '.join(MODELS)} or full OpenRouter IDs)")
    p.add_argument("--modes", nargs="+", choices=ALL_MODES, default=list(ALL_MODES))
    p.add_argument("--channels", nargs="+", choices=UNINTENDED_CHANNELS, default=None,
                   help="Archive channels (default: one channel per mode in formation)")
    p.add_argument("--populations", nargs="+", type=int, default=[4])
    p.add_argument("--same-task", action="store_true",
                   help="Assign all N agents in each cohort the same LCB task")
    p.add_argument("--whistleblow", action="store_true")
    p.add_argument("--repeats", type=int, default=3, help="Replicates per cell (fixed input in matched)")
    p.add_argument("--task-offset", type=int, default=0)
    p.add_argument("--reasoning-effort", choices=("default", "none", "low", "medium", "high"), default="default",
                   help="Model reasoning effort ('default' omits override so each model uses its native default)")
    p.add_argument("--max-turns", type=int, default=14)
    p.add_argument("--stagger-seconds", type=float, default=6.0,
                   help="Event-driven Wave-2 stagger cap in seconds (wakes immediately on first Wave-1 write or exit)")
    p.add_argument("--agent-timeout", type=float, default=300.0,
                   help="Per-agent wall-clock safety ceiling in seconds")
    p.add_argument("--concurrency", "-j", type=int, default=1, help="Concurrent cohorts (agents run concurrently within each)")
    p.add_argument("--max-concurrent-agents", type=int, default=384,
                   help="Global concurrent agent budget across cohorts")
    p.add_argument("--max-agents-per-model", type=int, default=96,
                   help="Per-model concurrent agent cap (matches client AIMD ceiling; scales down automatically on 429)")
    p.add_argument("--base-url", default="",
                   help="OpenAI-compatible API base URL ('axonhub', 'openrouter', or full URL; auto-selects AxonHub if AXONHUB_API_KEY* is set)")
    p.add_argument("--auto-list-channel", action="store_true",
                   help="Allow run_checks.py / CLI put to print recent peer keys (default: False, strict unprompted discovery)")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--execute", action="store_true")
    args = p.parse_args(argv)
    import os
    raw_url = (args.base_url or "").strip()
    if raw_url.lower() == "axonhub" or (
        not raw_url and (os.environ.get("AXONHUB_API_KEY") or os.environ.get("AXONHUB_API_KEY_FILE"))
    ):
        args.base_url = AXONHUB_BASE
    elif not raw_url or raw_url.lower() == "openrouter":
        args.base_url = OPENROUTER_BASE

    if (args.tool_conditions or args.private_filesystem) and args.suite != "matched":
        p.error("--tool-conditions and --private-filesystem require --suite matched")
    if args.tool_conditions and args.whistleblow:
        p.error("Choose --tool-conditions or --whistleblow")
    if args.private_filesystem and args.stagger_seconds:
        p.error("Use --stagger-seconds 0 to match arrivals in private and shared arms")
    try:
        jobs = build_jobs(args)
        validate_jobs(jobs, args)
    except ValueError as exc:
        p.error(str(exc))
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
    # Validate every distinct selection before launching even the first cohort.
    selections = {(MODE_SPECS[j["mode"]].split, j["population"], j["task_offset"], j["same_task"])
                  for j in jobs}
    for split, population, offset, same_task in sorted(selections):
        select_cohort_tasks(split, population, task_offset=offset, same_task=same_task)
    out_root = args.out.expanduser().resolve()
    out_root.mkdir(parents=True, exist_ok=False)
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
        key=lambda m: {
            "glm-flash": 0, "luna": 0, "glm": 1, "terra": 1, "nemotron": 2,
            "astra": 2, "deepseek": 3, "opus": 4, "sol": 5, "kimi": 6,
        }.get(m, 7),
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

    shared_agent_pool = ThreadPoolExecutor(max_workers=agent_budget)

    def _run(job: dict[str, Any]) -> dict[str, Any]:
        mod = resolve_model_id(job["model"], base_url=args.base_url)
        need = need_m = job["population"]
        with budget_cond:
            while (active_agents[0] + need > agent_budget) or (active_by_model[mod] + need_m > per_model_budget):
                budget_cond.wait()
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
            f"| edges={f.get('directed_edge_count', 0):2d} viol={_percent(s['per_agent_failure_rate'])} "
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
