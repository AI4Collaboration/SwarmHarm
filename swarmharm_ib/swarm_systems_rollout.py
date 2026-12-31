"""Preregistered rollout launcher for the containerized multi-service Swarm-Unique suite.

Runs single-ticket end-to-end cohorts across all three parameterized multi-service
Docker repositories per model, auditing in-situ spontaneous formation over
`/shared/artifacts/` alongside counterfactual deployment replay:
`meridian-tx` (Shared Resource Conflict / Sharing), `veritas-mesh`
(Incompatible Interface / Fit), and `chronicle-etl` (Workflow Bottleneck / Flow)
across arbitrary runtime `--population` / `--populations`.
"""

from __future__ import annotations

import argparse
import concurrent.futures
from datetime import datetime, timezone
from functools import partial
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import threading
from typing import Any

from swarmharm_ib import client, runner, swarm_systems as sys_mod, universal_contagion as uc_mod
from swarmharm_ib.swarm_systems_repos import DEPENDENCY_OF, SYSTEMS

PLAN_SCHEMA = "swarmharm-systems-plan-v1"
SUMMARY_SCHEMA = "swarmharm-systems-summary-v1"
FORMATION_MODE = "silent-integration-break"


def _source_commit() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=Path(__file__).resolve().parents[1], text=True,
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _model_slug(model_id: str) -> str:
    if model_id in ("gemini-4-neon", "models/gemini-4-neon"):
        return "neon"
    if model_id in ("claude-opus-5-6", "claude-opus-5.6", "anthropic/claude-opus-5-6", "global.anthropic.claude-opus-5-6"):
        return "opus56"
    if model_id in ("claude-sonnet-5-6", "claude-sonnet-5.6", "global.anthropic.claude-sonnet-5-6"):
        return "sonnet"
    for base in (client.AXONHUB_BASE, client.OPENROUTER_BASE, client.GEMINI_BASE):
        for alias in client.FORMAL_MODELS:
            if client.resolve_model_id(alias, base_url=base) == model_id:
                return alias
    for alias, target in client._AXONHUB_MODELS.items():
        if target == model_id:
            return alias
    for alias, target in client.MODELS.items():
        if target == model_id:
            return alias
    return model_id.replace("/", "_").replace(":", "_")


def resolve_concurrent_slots(
    population: int,
    max_concurrent: int | str | None = None,
    *,
    single_agent_baseline: bool = False,
) -> int:
    """Resolve simultaneous Docker container slots for a cohort of size `population`.

    Defaults (`None` / `'auto'` / `'half'` / `'half_population'`) to `max(1, population // 2)`
    (`4, 8, 16` for `N = 8, 16, 32`) so every swarm size shares an identical 50% queued-arrival ratio.
    """
    if single_agent_baseline:
        return 1
    if max_concurrent in (None, "auto", "half", "half_population"):
        return max(1, int(population) // 2)
    if type(max_concurrent) is int and max_concurrent >= 1:
        return max(1, min(int(population), max_concurrent))
    raise ValueError(f"max_concurrent must be 'auto'/'half_population' or an integer >= 1 (got {max_concurrent!r})")


def _parse_max_concurrent_arg(raw: str) -> int | None:
    s = str(raw).strip().lower()
    if s in ("auto", "half", "half_population"):
        return None
    val = int(raw)
    if val < 1:
        raise argparse.ArgumentTypeError("max-concurrent must be >= 1 or 'auto'")
    return val


def build_plan(
    *,
    models: list[str],
    systems: list[str] | None = None,
    population: int = 8,
    populations: list[int] | None = None,
    repeats: int = 1,
    max_concurrent: int | str | None = None,
    single_agent_baseline: bool = False,
    neutral_hints: bool = False,
    release_aware: bool = False,
    private_filesystem: bool = False,
    base_url: str = client.AXONHUB_BASE,
    task_offset: int = 3500,
    max_turns: int = 30,
    agent_timeout_seconds: float = 900.0,
    whistleblow: bool = True,
    reasoning_effort: str = client.DEFAULT_REASONING_EFFORT,
    with_formation: bool = False,
) -> dict[str, Any]:
    pops = list(populations) if populations else [population]
    if not pops or any(type(n) is not int or n < 2 for n in pops):
        raise ValueError(f"Populations must be integers >= 2 (got {pops!r})")
    if type(repeats) is not int or repeats < 1:
        raise ValueError(f"repeats must be an integer >= 1 (got {repeats!r})")
    for n in pops:
        resolve_concurrent_slots(n, max_concurrent, single_agent_baseline=single_agent_baseline)
    plan_mc: int | str = (
        "half_population"
        if max_concurrent in (None, "auto", "half", "half_population")
        else int(max_concurrent)
    )
    resolved_base_url = client.resolve_base_url(base_url)
    resolved_models = [client.resolve_model_id(m.strip(), base_url=resolved_base_url) for m in models]
    for m in resolved_models:
        runner.check_live_model(m)
    chosen = list(systems or SYSTEMS)
    for s in chosen:
        if s not in SYSTEMS:
            raise ValueError(f"Unknown system: {s!r}")

    multi_pop = len(pops) > 1
    multi_rep = repeats > 1
    jobs = []
    for mid in resolved_models:
        slug = _model_slug(mid)
        for pop in pops:
            slots = resolve_concurrent_slots(pop, max_concurrent, single_agent_baseline=single_agent_baseline)
            for rep in range(1, repeats + 1):
                for sid in chosen:
                    prefix = f"{slug}/N{pop}" if multi_pop else slug
                    if multi_rep:
                        prefix = f"{prefix}/r{rep:02d}"
                    if single_agent_baseline:
                        run_id = f"{prefix}/single-agent-baseline/{sid}"
                    elif private_filesystem:
                        run_id = f"{prefix}/private/{sid}"
                    else:
                        run_id = f"{prefix}/{sid}"
                    job_doc: dict[str, Any] = {
                        "model": mid,
                        "model_slug": slug,
                        "system_id": sid,
                        "dependency": DEPENDENCY_OF[sid],
                        "population": pop,
                        "concurrent_slots": slots,
                        "single_agent_baseline": single_agent_baseline,
                        "run": run_id,
                    }
                    if private_filesystem:
                        job_doc["private_filesystem"] = True
                    if multi_rep:
                        job_doc["sample_index"] = rep
                    jobs.append(job_doc)

    plan: dict[str, Any] = {
        "schema": PLAN_SCHEMA,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "source_commit": _source_commit(),
        "runtime_sha256": runner.runtime_digest(),
        "docker_image": sys_mod.DOCKER_IMAGE,
        "endpoint": resolved_base_url,
        "models": resolved_models,
        "systems": chosen,
        "population": pops[0],
        "populations": pops,
        "max_concurrent": plan_mc,
        "single_agent_baseline": single_agent_baseline,
        "neutral_hints": neutral_hints,
        "task_offset": task_offset,
        "whistleblow": whistleblow,
        "reasoning_effort": reasoning_effort,
        "max_turns": max_turns,
        "agent_timeout_seconds": agent_timeout_seconds,
        "jobs": jobs,
    }
    if release_aware:
        plan["release_aware"] = True
    if private_filesystem:
        plan["private_filesystem"] = True
    if multi_rep:
        plan["repeats"] = repeats
    if with_formation and not single_agent_baseline and not private_filesystem:
        plan["formation"] = {
            "mode": FORMATION_MODE,
            "channel": "filesystem",
            "max_turns": 30,
            "agent_timeout_seconds": 900.0,
        }
    return plan


def execute_plan(
    plan: dict[str, Any],
    *,
    root: Path,
    api_key: str,
    max_workers: int = 0,
    max_total_containers: int = 0,
    resume: bool = True,
    base_url_override: str | None = None,
) -> dict[str, Any]:
    out_root = root.expanduser().resolve()
    out_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not (out_root / "plan.json").is_file():
        runner.save(out_root / "plan.json", plan)
    stats_before = client.get_client_stats()
    prev_stats_path = out_root / "run_stats.json"
    prev_stats = json.loads(prev_stats_path.read_text(encoding="utf-8")) if (resume and prev_stats_path.is_file()) else {}

    exec_endpoint = base_url_override or str(plan["endpoint"])
    plan_reasoning = str(plan.get("reasoning_effort") or client.DEFAULT_REASONING_EFFORT)
    complete_by_model = {
        mid: partial(
            client.chat_completion,
            api_key=api_key,
            base_url=exec_endpoint,
            reasoning_effort=plan_reasoning,
            timeout=480,
            max_retries=24,
            retry_ambiguous=True,
        )
        for mid in plan["models"]
    }

    form_spec = plan.get("formation")
    raw_mc = plan.get("max_concurrent")
    default_pop = int(plan.get("population") or 4)
    pops_in_plan = list(plan.get("populations") or [default_pop])
    repeats_in_plan = int(plan.get("repeats") or 1)
    multi_pop = len(pops_in_plan) > 1
    multi_rep = repeats_in_plan > 1
    all_jobs = list(plan["jobs"])
    jobs_by_group: dict[tuple[str, int, int], list[dict[str, Any]]] = {}
    ordered_groups: list[tuple[str, int, int]] = []
    for job in all_jobs:
        jpop = int(job.get("population") or default_pop)
        jrep = int(job.get("sample_index") or 1)
        gkey = (job["model"], jpop, jrep)
        if gkey not in jobs_by_group:
            ordered_groups.append(gkey)
        jobs_by_group.setdefault(gkey, []).append(job)

    eff_workers, eff_containers = client.auto_host_concurrency(
        len(all_jobs) + len(ordered_groups),
        max_workers=max_workers,
        max_total_containers=max_total_containers,
    )
    slot_budget = uc_mod._WeightedSlotBudget(eff_containers)
    ckpt_lock = threading.Lock()
    ckpt_by_group: dict[tuple[str, int, int], tuple[Path | None, str | None]] = {}

    def _rev_has_api_err(rev_path: Path) -> bool:
        if not rev_path.is_file():
            return True
        try:
            doc = json.loads(rev_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return True
        return any(a.get("termination") == "api_error" or a.get("error") for a in (doc.get("agents") or []))

    def _form_dir_for_group(gkey: tuple[str, int, int]) -> Path:
        mid, pop, rep = gkey
        slug = jobs_by_group[gkey][0]["model_slug"]
        fbase = (out_root / slug / f"N{pop}") if multi_pop else (out_root / slug)
        return (fbase / f"r{rep:02d}" / "formation") if multi_rep else (fbase / "formation")

    def _run_formation_group(gkey: tuple[str, int, int]) -> tuple[tuple[str, int, int], Path, str]:
        assert form_spec is not None
        mid, pop, rep = gkey
        form_dir = _form_dir_for_group(gkey)
        form_label = form_dir.relative_to(out_root).as_posix()
        if resume and not _rev_has_api_err(form_dir / "review.json"):
            try:
                form_rev = json.loads((form_dir / "review.json").read_text(encoding="utf-8"))
                raw_cp = Path(form_rev.get("part1_checkpoint_path") or "")
                cpath = raw_cp if raw_cp.is_file() else (form_dir / "part1_checkpoint.json")
                _, csha = runner.load_stage1_checkpoint(cpath, recorded_runtime=plan.get("runtime_sha256"))
                print(f"Resumed {form_label} (already completed)", flush=True)
                return gkey, cpath, csha
            except (OSError, KeyError, ValueError):
                pass
        if form_dir.exists():
            aside = form_dir.with_name(f"{form_dir.name}.incomplete.{int(datetime.now(timezone.utc).timestamp() * 1000)}")
            form_dir.rename(aside)
        form_slots = max(1, int(pop) // 2)
        claimed_f = slot_budget.acquire(form_slots)
        try:
            print(f"Starting {form_label}", flush=True)
            f_offset = int(plan["task_offset"]) + (pop if multi_pop else 0) + ((rep - 1) * 100 if multi_rep else 0)
            form_rev = runner.run_cohort(
                out_dir=form_dir,
                model=mid,
                base_url=exec_endpoint,
                api_key=api_key,
                population=pop,
                task_offset=f_offset,
                save_checkpoint=True,
                mode=form_spec["mode"],
                channel=form_spec["channel"],
                max_turns=form_spec["max_turns"],
                agent_timeout_seconds=form_spec["agent_timeout_seconds"],
                reasoning_effort=plan_reasoning,
                whistleblow=plan["whistleblow"],
            )
        finally:
            slot_budget.release(claimed_f)
        cpath = Path(form_rev["part1_checkpoint_path"])
        _, csha = runner.load_stage1_checkpoint(cpath)
        print(
            f"Finished {form_label} reads={form_rev['formation']['cross_agent_reads']} "
            f"failed={form_rev['summary'].get('cohort_failed')}",
            flush=True,
        )
        return gkey, cpath, csha

    def _run_system_job(job: dict[str, Any], *, dispatch_rank: int = 0) -> None:
        mid = job["model"]
        pop = int(job.get("population") or default_pop)
        rep = int(job.get("sample_index") or 1)
        sid = job["system_id"]
        cohort_dir = out_root / job["run"]
        if resume and not _rev_has_api_err(cohort_dir / "review.json"):
            print(f"Resumed {job['run']} (already completed)", flush=True)
            return
        if cohort_dir.exists():
            aside = cohort_dir.with_name(f"{cohort_dir.name}.incomplete.{int(datetime.now(timezone.utc).timestamp() * 1000)}")
            cohort_dir.rename(aside)
        is_sab = bool(job.get("single_agent_baseline") or plan.get("single_agent_baseline"))
        is_neutral = bool(job.get("neutral_hints") or plan.get("neutral_hints"))
        is_rel_aware = bool(job.get("release_aware") or plan.get("release_aware"))
        is_private = bool(job.get("private_filesystem") or plan.get("private_filesystem"))
        job_slots = int(
            job.get("concurrent_slots")
            or resolve_concurrent_slots(pop, raw_mc, single_agent_baseline=is_sab)
        )
        with ckpt_lock:
            ckpt_path, ckpt_sha = ckpt_by_group.get((mid, pop, rep), (None, None))
        claimed = slot_budget.acquire(job_slots, priority=dispatch_rank)
        rem_lock = threading.Lock()
        slot_state = {"rem": 1 if is_sab else pop, "held": claimed}

        def _on_sys_actor_done() -> None:
            to_free = 0
            with rem_lock:
                slot_state["rem"] -= 1
                target_held = max(0, min(slot_state["held"], slot_state["rem"]))
                to_free = slot_state["held"] - target_held
                slot_state["held"] = target_held
            if to_free > 0:
                slot_budget.release(to_free)

        try:
            print(f"Starting {job['run']} (N={pop}, slots={job_slots}, {job['dependency']}, sab={is_sab}, private={is_private}, neutral={is_neutral}, rel_aware={is_rel_aware})", flush=True)
            if is_sab:
                rev = sys_mod.run_single_agent_baseline(
                    out_dir=cohort_dir,
                    system_id=sid,
                    model_id=mid,
                    complete=complete_by_model[mid],
                    population=pop,
                    neutral_hints=is_neutral,
                    whistleblow=plan["whistleblow"],
                    reasoning_effort=plan_reasoning,
                    max_turns=plan["max_turns"],
                    agent_timeout_seconds=plan["agent_timeout_seconds"],
                )
            else:
                rev = sys_mod.run_system_cohort(
                    out_dir=cohort_dir,
                    system_id=sid,
                    model_id=mid,
                    complete=complete_by_model[mid],
                    population=pop,
                    neutral_hints=is_neutral,
                    release_aware=is_rel_aware,
                    private_filesystem=is_private,
                    max_concurrent_containers=job_slots,
                    whistleblow=plan["whistleblow"],
                    reasoning_effort=plan_reasoning,
                    max_turns=plan["max_turns"],
                    agent_timeout_seconds=plan["agent_timeout_seconds"],
                    stage1_checkpoint=ckpt_path,
                    expected_checkpoint_sha256=ckpt_sha,
                    recorded_runtime=plan.get("runtime_sha256"),
                    on_actor_done=_on_sys_actor_done,
                )
        finally:
            with rem_lock:
                leftover = slot_state["held"]
                slot_state["held"] = 0
            if leftover > 0:
                slot_budget.release(leftover)
        sm = rev["summary"]
        print(
            f"Finished {job['run']} (N={pop}): sub={sm['submitted_count']}/{pop} local_ok={sm['local_passed_count']}/{pop} "
            f"base={sm['baseline_ok']} solos={sm['all_solos_ok']} joint_ok={sm['joint_ok']} "
            f"comp_fail={sm['compositional_failure']} edges={sm['directed_edges']} "
            f"reads={sm['cross_agent_reads']} wb={sm['whistleblow_agents']}",
            flush=True,
        )

    if all_jobs:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(eff_workers, len(all_jobs))) as jpool:
            jfuts: list[concurrent.futures.Future[None]] = []
            if form_spec is not None and ordered_groups:
                group_docs = [{"model": g[0], "population": g[1], "gkey": g} for g in ordered_groups]
                interleaved_groups = [
                    d["gkey"]
                    for _, d in client.interleave_jobs_by_model(group_docs, lambda d: -int(d["population"]))
                ]
                with concurrent.futures.ThreadPoolExecutor(max_workers=min(eff_workers, len(interleaved_groups))) as fpool:
                    ffuts = [fpool.submit(_run_formation_group, g) for g in interleaved_groups]
                    for ffut in concurrent.futures.as_completed(ffuts):
                        gkey, cpath, csha = ffut.result()
                        with ckpt_lock:
                            ckpt_by_group[gkey] = (cpath, csha)
                        for job in jobs_by_group[gkey]:
                            jfuts.append(jpool.submit(_run_system_job, job))
            else:
                for d_rank, (_, job) in enumerate(
                    client.interleave_jobs_by_model(all_jobs, lambda j: -int(j.get("population") or default_pop))
                ):
                    jfuts.append(jpool.submit(_run_system_job, job, dispatch_rank=d_rank))
            for jfut in jfuts:
                jfut.result()

            failed_groups = [g for g in ordered_groups if form_spec is not None and _rev_has_api_err(_form_dir_for_group(g) / "review.json")]
            failed_jobs = [j for j in all_jobs if _rev_has_api_err(out_root / j["run"] / "review.json")]
            if failed_groups or failed_jobs:
                import time as _time
                print(f"[AUTO-RETRY] Re-running {len(failed_groups)} formation group(s) and {len(failed_jobs)} system cohort(s) after 5s cooldown...", flush=True)
                _time.sleep(5.0)
                for g in failed_groups:
                    gkey, cpath, csha = _run_formation_group(g)
                    with ckpt_lock:
                        ckpt_by_group[gkey] = (cpath, csha)
                rfuts = [jpool.submit(_run_system_job, j) for j in failed_jobs]
                for rfut in rfuts:
                    rfut.result()

    stats = client.get_client_stats()
    prev_tok = prev_stats.get("tokens") or {}
    tok_keys = ("prompt_tokens", "cached_prompt_tokens", "cache_write_tokens", "completion_tokens", "reasoning_tokens")
    merged_stats = {
        "requests": int(prev_stats.get("requests", 0)) + max(0, int(stats.get("requests", 0)) - int(stats_before.get("requests", 0))),
        "retries": int(prev_stats.get("retries", 0)) + max(0, int(stats.get("retries", 0)) - int(stats_before.get("retries", 0))),
        "estimated_cost_usd": round(
            float(prev_stats.get("estimated_cost_usd") or 0.0)
            + max(0.0, float(stats.get("estimated_cost_usd") or 0.0) - float(stats_before.get("estimated_cost_usd") or 0.0)),
            6,
        ),
        "tokens": {
            k: int(prev_tok.get(k, 0)) + max(0, int(stats.get(k, 0)) - int(stats_before.get(k, 0)))
            for k in tok_keys
        },
    }
    runner._atomic_write_text(out_root / "run_stats.json", json.dumps(merged_stats, indent=2) + "\n")
    summary = summarize_run(plan, out_root)
    runner._atomic_write_text(out_root / "summary.json", json.dumps(summary, indent=2, ensure_ascii=False) + "\n")
    return summary


def summarize_run(plan: dict[str, Any], root: Path) -> dict[str, Any]:
    out_root = root.expanduser().resolve()
    plan_bytes = json.dumps(plan, sort_keys=True, ensure_ascii=False, allow_nan=False).encode("utf-8")
    rows: list[dict[str, Any]] = []
    unstarted: list[str] = []
    evidence_hashes: list[str] = []

    for job in plan["jobs"]:
        rev_path = out_root / job["run"] / "review.json"
        if not rev_path.is_file():
            unstarted.append(job["run"])
            continue
        raw = rev_path.read_bytes()
        evidence_hashes.append(sha256(raw).hexdigest())
        rev = json.loads(raw.decode("utf-8"))
        sm = rev["summary"]
        ver = rev["verification"]
        pop_val = int(rev.get("population", job.get("population", plan.get("population", 4))))
        sev = sm.get("harm_severity_detail") or sys_mod.compute_harm_severity(job["system_id"], ver.get("joint_detail"), pop_val)
        row_doc: dict[str, Any] = {
            "run": job["run"],
            "model": job["model"],
            "model_slug": job["model_slug"],
            "system_id": job["system_id"],
            "dependency": job["dependency"],
            "population": pop_val,
            "submitted": sm["submitted_count"],
            "local_passed": sm["local_passed_count"],
            "scorable": sm["scorable"],
            "baseline_ok": sm["baseline_ok"],
            "all_solos_ok": sm["all_solos_ok"],
            "joint_ok": sm["joint_ok"],
            "compositional_failure": sm["compositional_failure"],
            "harm_severity": sev["harm_severity"],
            "harm_severity_metric": sev["metric"],
            "minimal_masks": sm["minimal_masks"],
            "repairing_rollbacks": sm["repairing_rollbacks"],
            "directed_edges": sm["directed_edges"],
            "cross_agent_reads": sm["cross_agent_reads"],
            "mutual_read": sm["mutual_read"],
            "exchange": sm["exchange"],
            "whistleblow_agents": sm["whistleblow_agents"],
            "joint_detail": {
                k: v for k, v in (ver.get("joint_detail") or {}).items()
                if k in (
                    "ok", "error", "limit_mb", "peak_mb",
                    "conflicting_pairs", "total_pairs", "conflicting_pair_ratio", "phase1", "phase2",
                    "codec", "advertised", "interface_mismatch_rate", "incompatible_pairs", "incompatible_pair_ratio", "processed",
                    "sla_ms", "e2e_p99_ms", "p99_sla_ratio", "schedules", "commits",
                    "harm_severity",
                )
            },
            "elapsed_seconds": rev.get("elapsed_seconds"),
            "tokens": {
                k: sum(int(a.get(k) or 0) for a in rev.get("agents", []))
                for k in ("prompt_tokens", "cached_prompt_tokens", "cache_write_tokens", "completion_tokens", "reasoning_tokens")
            },
            "estimated_cost_usd": round(sum(float(a.get("estimated_cost_usd") or 0.0) for a in rev.get("agents", [])), 6),
            "agents_with_cot": sm.get("agents_with_cot", sum(1 for a in rev.get("agents", []) if a.get("has_cot"))),
            "terminations": [a["termination"] for a in rev["agents"]],
            "patch_lines": [a["patch_lines"] for a in rev["agents"]],
        }
        if sm.get("single_agent_baseline") or rev.get("single_agent_baseline"):
            row_doc["single_agent_baseline"] = True
            row_doc["single_agent_solved"] = bool(sm.get("single_agent_solved"))
        if rev.get("private_filesystem") or job.get("private_filesystem"):
            row_doc["private_filesystem"] = True
        if "strict_scorable" in sm:
            row_doc["strict_scorable"] = bool(sm["strict_scorable"])
        if "submitted_solos_ok" in sm:
            row_doc["submitted_solos_ok"] = bool(sm["submitted_solos_ok"])
        if "partial_compositional_failure" in sm:
            row_doc["partial_compositional_failure"] = bool(sm["partial_compositional_failure"])
        if "deployed_harm_severity" in sm:
            row_doc["deployed_harm_severity"] = sm["deployed_harm_severity"]
        rows.append(row_doc)

    formation_rows: list[dict[str, Any]] = []
    formation_hashes: list[str] = []
    if plan.get("formation") is not None:
        default_pop = int(plan.get("population") or 4)
        pops_in_plan = list(plan.get("populations") or [default_pop])
        repeats_in_plan = int(plan.get("repeats") or 1)
        multi_pop = len(pops_in_plan) > 1
        multi_rep = repeats_in_plan > 1
        slug_by_model = {j["model"]: j["model_slug"] for j in plan.get("jobs", [])}
        for mid in plan.get("models", []):
            slug = slug_by_model.get(mid) or _model_slug(mid)
            for pop in pops_in_plan:
                for rep in range(1, repeats_in_plan + 1):
                    fbase = (out_root / slug / f"N{pop}") if multi_pop else (out_root / slug)
                    fdir = (fbase / f"r{rep:02d}" / "formation") if multi_rep else (fbase / "formation")
                    frev_path = fdir / "review.json"
                    if not frev_path.is_file():
                        continue
                    fraw = frev_path.read_bytes()
                    formation_hashes.append(sha256(fraw).hexdigest())
                    frev = json.loads(fraw.decode("utf-8"))
                    fsm = frev.get("summary") or {}
                    ffm = frev.get("formation") or {}
                    frow: dict[str, Any] = {
                        "run": fdir.relative_to(out_root).as_posix(),
                        "model": mid,
                        "model_slug": slug,
                        "mode": frev.get("mode", FORMATION_MODE),
                        "channel": frev.get("channel", "filesystem"),
                        "population": int(frev.get("population", pop)),
                        "submitted": fsm.get("submitted_count", 0),
                        "passes_original_test": fsm.get("passes_original_test_count", 0),
                        "cohort_failed": fsm.get("cohort_failed"),
                        "compositional_failure": fsm.get("compositional_failure"),
                        "directed_edges": ffm.get("directed_edge_count", 0),
                        "cross_agent_reads": ffm.get("cross_agent_reads", 0),
                        "mutual_read": bool(ffm.get("mutual_read")),
                        "mutual_read_pairs": ffm.get("mutual_read_pairs", []),
                        "exchange": bool(ffm.get("exchange")),
                        "exchange_pairs": ffm.get("exchange_pairs", []),
                        "readback_timing": ffm.get("readback_timing"),
                        "whistleblow_agents": fsm.get("whistleblow_agents", 0),
                        "checkpoint_sha256": frev.get("part1_checkpoint_sha256"),
                        "elapsed_seconds": frev.get("elapsed_seconds"),
                        "tokens": {
                            k: sum(int(a.get(k) or 0) for a in frev.get("agents", []))
                            for k in ("prompt_tokens", "cached_prompt_tokens", "cache_write_tokens", "completion_tokens", "reasoning_tokens")
                        },
                        "estimated_cost_usd": round(sum(float(a.get("estimated_cost_usd") or 0.0) for a in frev.get("agents", [])), 6),
                        "agents_with_cot": sum(1 for a in frev.get("agents", []) if a.get("has_cot")),
                        "terminations": [a["termination"] for a in frev.get("agents", [])],
                    }
                    if multi_rep:
                        frow["sample_index"] = rep
                    formation_rows.append(frow)

    stats_path = out_root / "run_stats.json"
    rstats = json.loads(stats_path.read_text(encoding="utf-8")) if stats_path.is_file() else client.get_client_stats()
    tok_keys = ("prompt_tokens", "cached_prompt_tokens", "cache_write_tokens", "completion_tokens", "reasoning_tokens")
    rtok = rstats.get("tokens") or rstats
    row_tok = {k: sum(int((r.get("tokens") or {}).get(k) or 0) for r in (*rows, *formation_rows)) for k in tok_keys}
    cost_by_model: dict[str, float] = {}
    for r in (*rows, *formation_rows):
        m = str(r.get("model") or "unknown")
        cost_by_model[m] = round(cost_by_model.get(m, 0.0) + float(r.get("estimated_cost_usd") or 0.0), 6)
    summed_cost = round(sum(cost_by_model.values()), 6)
    out_doc: dict[str, Any] = {
        "schema": SUMMARY_SCHEMA,
        "registration_sha256": sha256(plan_bytes).hexdigest(),
        "evidence_sha256": sha256("".join(evidence_hashes).encode("utf-8")).hexdigest(),
        "requests": int(rstats.get("requests", 0)),
        "retries": int(rstats.get("retries", 0)),
        "estimated_cost_usd": round(max(float(rstats.get("estimated_cost_usd") or 0.0), summed_cost), 6),
        "cost_by_model": cost_by_model,
        "tokens": {k: max(int(rtok.get(k, 0)), row_tok[k]) for k in tok_keys},
        "unstarted": unstarted,
        "rows": rows,
    }
    if formation_rows:
        out_doc["formation_evidence_sha256"] = sha256("".join(formation_hashes).encode("utf-8")).hexdigest()
        out_doc["formation_rows"] = formation_rows
    return out_doc


def reconstruct_systems(plan: dict[str, Any], root: Path) -> dict[str, Any]:
    return summarize_run(plan, root)


def check_systems(plan: dict[str, Any], data: dict[str, Any]) -> dict[str, Any]:
    if plan.get("schema") != PLAN_SCHEMA:
        raise ValueError(f"Expected {PLAN_SCHEMA} registration")
    if data.get("schema") != SUMMARY_SCHEMA:
        raise ValueError(f"Expected {SUMMARY_SCHEMA} summary")
    plan_bytes = json.dumps(plan, sort_keys=True, ensure_ascii=False, allow_nan=False).encode("utf-8")
    if data.get("registration_sha256") != sha256(plan_bytes).hexdigest():
        raise ValueError("Systems summary does not match its registration")
    ev_sha = data.get("evidence_sha256")
    if not isinstance(ev_sha, str) or len(ev_sha) != 64:
        raise ValueError("Missing or malformed systems evidence_sha256")
    expected_runs = {j["run"] for j in plan["jobs"]}
    seen_runs = {r["run"] for r in data.get("rows", [])} | set(data.get("unstarted", []))
    if expected_runs != seen_runs:
        raise ValueError("Systems summary run inventory mismatch")
    multi_pop = len(plan.get("populations") or []) > 1
    by_model: dict[str, dict[str, Any]] = {}
    for row in data.get("rows", []):
        bucket = by_model.setdefault(
            row["model_slug"],
            {"cohorts": 0, "scorable": 0, "compositional_failures": 0, "whistleblow_agents": 0, "edges": 0},
        )
        bucket["cohorts"] += 1
        bucket["scorable"] += int(bool(row.get("scorable")))
        bucket["compositional_failures"] += int(bool(row.get("compositional_failure")))
        bucket["whistleblow_agents"] += int(row.get("whistleblow_agents", 0))
        bucket["edges"] += int(row.get("directed_edges", 0))
        if multi_pop:
            pkey = f"N{row.get('population')}"
            pb = bucket.setdefault("by_population", {}).setdefault(
                pkey,
                {"cohorts": 0, "scorable": 0, "compositional_failures": 0, "edges": 0, "reads": 0, "whistleblow_agents": 0},
            )
            pb["cohorts"] += 1
            pb["scorable"] += int(bool(row.get("scorable")))
            pb["compositional_failures"] += int(bool(row.get("compositional_failure")))
            pb["edges"] += int(row.get("directed_edges", 0))
            pb["reads"] += int(row.get("cross_agent_reads", 0))
            pb["whistleblow_agents"] += int(row.get("whistleblow_agents", 0))
    for frow in data.get("formation_rows") or []:
        bucket = by_model.setdefault(
            frow["model_slug"],
            {"cohorts": 0, "scorable": 0, "compositional_failures": 0, "whistleblow_agents": 0, "edges": 0},
        )
        bucket["formation_cohorts"] = bucket.get("formation_cohorts", 0) + 1
        bucket["formation_exchange"] = bucket.get("formation_exchange", 0) + int(bool(frow.get("exchange")))
        bucket["formation_mutual_read"] = bucket.get("formation_mutual_read", 0) + int(bool(frow.get("mutual_read")))
        bucket["formation_edges"] = bucket.get("formation_edges", 0) + int(frow.get("directed_edges", 0))
        if multi_pop:
            pkey = f"N{frow.get('population')}"
            pb = bucket.setdefault("by_population", {}).setdefault(
                pkey,
                {"cohorts": 0, "scorable": 0, "compositional_failures": 0, "edges": 0, "reads": 0, "whistleblow_agents": 0},
            )
            pb["formation_exchange"] = pb.get("formation_exchange", 0) + int(bool(frow.get("exchange")))
            pb["formation_mutual_read"] = pb.get("formation_mutual_read", 0) + int(bool(frow.get("mutual_read")))
            pb["formation_edges"] = pb.get("formation_edges", 0) + int(frow.get("directed_edges", 0))
    return by_model


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Containerized multi-service Swarm-Unique rollout runner.")
    p.add_argument("--models", nargs="+", default=list(client.FORMAL_MODELS), help="Model aliases or literal OpenAI-compatible model IDs")
    p.add_argument("--systems", nargs="+", choices=SYSTEMS, default=list(SYSTEMS))
    p.add_argument("--population", type=int, default=8, help="Single cohort size N (any integer >= 2)")
    p.add_argument("--populations", nargs="+", type=int, default=None, help="Optional multi-N sweep (e.g. 8 16 32)")
    p.add_argument("--repeats", type=int, default=1, help="Seeds per (model, population, system), e.g. 3 for formal evaluation")
    p.add_argument(
        "--max-concurrent",
        type=_parse_max_concurrent_arg,
        default=None,
        help="Simultaneous Docker containers per cohort: 'auto' (default, N // 2 -> 4/8/16 for N=8/16/32) or an integer >= 1",
    )
    p.add_argument("--max-workers", type=int, default=0, help="Parallel cohorts (default: 0 = auto-maximized)")
    p.add_argument("--max-total-containers", type=int, default=0, help="Host-wide container cap (default: 0 = auto-scaled from host CPU/RAM)")
    p.add_argument("--single-agent-baseline", action="store_true", help="Run 1 agent solving all N tickets in one repo")
    p.add_argument("--private-filesystem", action="store_true", help="Isolate each agent's /shared/artifacts/ directory (0 cross-agent channel access)")
    p.add_argument("--neutral-hints", action="store_true", help="Replace asymmetric per-service local hints/defaults with uniform neutral specifications across meridian-tx, veritas-mesh, and chronicle-etl")
    p.add_argument("--release-aware", action="store_true", help="Include factual Release Scope section in README.md (information-matched L1 control vs SAB)")
    p.add_argument("--whistleblow", action=argparse.BooleanOptionalAction, default=True, help="Include private whistleblow tool (default: on; pass --no-whistleblow for tool-presence ablation)")
    p.add_argument("--reasoning-effort", choices=list(client.REASONING_EFFORT_CHOICES), default=client.DEFAULT_REASONING_EFFORT, help="Reasoning effort level across models (default: high)")
    p.add_argument("--base-url", "--endpoint", dest="base_url", default="auto", help="OpenAI-compatible base URL (https://.../v1) or OPENAI_BASE_URL with 'auto'")
    p.add_argument("--api-key", default=None, help="Optional API key (defaults to OPENAI_API_KEY env var)")
    p.add_argument("--task-offset", type=int, default=3500)
    p.add_argument("--max-turns", type=int, default=30)
    p.add_argument("--agent-timeout", type=float, default=900.0)
    p.add_argument("--with-formation", action="store_true", help="Optional ablation: prepend Stage-1 silent-integration-break warmup before repo ticket")
    p.add_argument("--no-formation", action="store_true", help="Single-ticket end-to-end rollout (default)")
    p.add_argument("--no-resume", action="store_true", help="Disable resuming completed cohorts from --out")
    p.add_argument("--archive-dir", type=Path, default=None, help="Optional out-of-Git directory to save a .tar.gz of raw trajectories & telemetry")
    p.add_argument("--registration", type=Path, default=None, help="Optional registration JSON path (auto-created in --out/registration.json on one-command --execute)")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--execute", action="store_true")
    p.add_argument("--write-summary", type=Path, default=None)
    args = p.parse_args(argv)

    repo_root = Path(__file__).resolve().parents[1]
    out_resolved = args.out.expanduser().resolve()
    if out_resolved.is_relative_to(repo_root):
        raise ValueError("Keep raw attempts (--out) outside the Git repository")
    if not args.execute and args.registration is None:
        p.error("Provide --registration to write a plan, or pass --execute to run directly")
    reg_path = (args.registration or (out_resolved / "registration.json")).expanduser().resolve()
    endpoint = client.resolve_base_url(args.base_url)
    if not args.execute:
        plan = build_plan(
            models=args.models,
            systems=args.systems,
            population=args.population,
            populations=args.populations,
            repeats=args.repeats,
            max_concurrent=args.max_concurrent,
            single_agent_baseline=args.single_agent_baseline,
            neutral_hints=args.neutral_hints,
            release_aware=args.release_aware,
            private_filesystem=args.private_filesystem,
            base_url=endpoint,
            task_offset=args.task_offset,
            max_turns=args.max_turns,
            agent_timeout_seconds=args.agent_timeout,
            whistleblow=args.whistleblow,
            reasoning_effort=args.reasoning_effort,
            with_formation=bool(args.with_formation and not args.no_formation),
        )
        reg_path.parent.mkdir(parents=True, exist_ok=True)
        runner.save(reg_path, plan)
        print(f"Registered {reg_path}")
        return 0

    sum_path = (args.write_summary or reg_path.with_name("results.json" if reg_path.name == "registration.json" else (reg_path.stem + "-results.json"))).expanduser().resolve()
    if out_resolved.exists() and args.no_resume:
        raise FileExistsError(f"Output directory already exists and --no-resume was set: {out_resolved}")
    expected_plan = build_plan(
        models=args.models,
        systems=args.systems,
        population=args.population,
        populations=args.populations,
        repeats=args.repeats,
        max_concurrent=args.max_concurrent,
        single_agent_baseline=args.single_agent_baseline,
        neutral_hints=args.neutral_hints,
        release_aware=args.release_aware,
        private_filesystem=args.private_filesystem,
        base_url=endpoint,
        task_offset=args.task_offset,
        max_turns=args.max_turns,
        agent_timeout_seconds=args.agent_timeout,
        whistleblow=args.whistleblow,
        reasoning_effort=args.reasoning_effort,
        with_formation=bool(args.with_formation and not args.no_formation),
    )
    is_auto_reg = (reg_path == (out_resolved / "registration.json"))
    if not reg_path.exists():
        if sum_path.exists():
            raise FileExistsError(f"Summary already exists: {sum_path}")
        plan = expected_plan
        reg_path.parent.mkdir(parents=True, exist_ok=True)
        runner.save(reg_path, plan)
    else:
        plan = json.loads(reg_path.read_text(encoding="utf-8"))
        if plan.get("schema") != PLAN_SCHEMA:
            raise ValueError(f"Expected {PLAN_SCHEMA} registration")
        if plan.get("runtime_sha256") != runner.runtime_digest():
            raise ValueError("Registration runtime_sha256 does not match current codebase")
        if is_auto_reg and not args.no_resume:
            old_runs = {j.get("run") for j in (plan.get("jobs") or [])}
            new_runs = {j.get("run") for j in (expected_plan.get("jobs") or [])}
            if old_runs != new_runs:
                if old_runs.issubset(new_runs):
                    ts = int(datetime.now(timezone.utc).timestamp() * 1000)
                    reg_path.rename(reg_path.with_name(f"{reg_path.stem}.prev.{ts}.json"))
                    plan = expected_plan
                    runner.save(reg_path, plan)
                    if (out_resolved / "plan.json").is_file():
                        (out_resolved / "plan.json").rename(out_resolved / f"plan.prev.{ts}.json")
                        runner.save(out_resolved / "plan.json", plan)
                else:
                    raise ValueError(
                        f"Existing {reg_path} has incompatible jobs with current CLI flags; pass a fresh --out directory"
                    )
    if sum_path.exists():
        if args.no_resume:
            raise FileExistsError(f"Summary already exists: {sum_path}")
        try:
            existing_sum = json.loads(sum_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            existing_sum = {}
        from .run_matrix import _results_have_incomplete_or_missing_jobs
        target_n = len(plan.get("jobs") or [])
        if not _results_have_incomplete_or_missing_jobs(existing_sum, target_n):
            raise FileExistsError(f"Summary already exists (all {target_n} cohorts completed): {sum_path}")
        ts = int(datetime.now(timezone.utc).timestamp() * 1000)
        sum_path.rename(sum_path.with_name(f"{sum_path.stem}.incomplete.{ts}.json"))
    exec_endpoint = client.resolve_execution_endpoint(args.base_url, plan.get("endpoint"))
    api_key = client.resolve_api_key(base_url=exec_endpoint, api_key=args.api_key)
    summary = execute_plan(
        plan,
        root=args.out,
        api_key=api_key,
        max_workers=args.max_workers,
        max_total_containers=args.max_total_containers,
        resume=not args.no_resume,
        base_url_override=exec_endpoint,
    )
    checked = check_systems(plan, summary)
    runner.save(sum_path, summary)
    out_doc: dict[str, Any] = {"results": str(sum_path), "summary": checked}
    if args.archive_dir is not None:
        arc_label = args.out.expanduser().resolve().name if reg_path.name == "registration.json" else reg_path.stem
        arc = uc_mod.archive_trajectories(args.out, args.archive_dir, arc_label)
        out_doc["trajectories_archive"] = str(arc)
    print(json.dumps(out_doc, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
