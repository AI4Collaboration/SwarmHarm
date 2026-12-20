"""Preregistered rollout launcher for the containerized multi-service Swarm-Unique suite.

Runs canonical Formation (`silent-integration-break` on `filesystem`) directly into
all three real multi-service Docker repositories per model (`meridian-edge` Sharing,
`veritas-mesh` Fit, `chronicle-etl` Flow) without feasible controls unless requested.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from functools import partial
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
from typing import Any

from swarmharm_ib import client, runner, swarm_systems as sys_mod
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
    for alias, target in client.MODELS.items():
        if target == model_id:
            return alias
    return model_id.replace("/", "_").replace(":", "_")


def build_plan(
    *,
    models: list[str],
    systems: list[str] | None = None,
    base_url: str = client.AXONHUB_BASE,
    task_offset: int = 3500,
    max_turns: int = 40,
    agent_timeout_seconds: float = 600.0,
    whistleblow: bool = True,
    with_formation: bool = True,
) -> dict[str, Any]:
    resolved_models = [client.resolve_model_id(m, base_url=base_url) for m in models]
    for m in resolved_models:
        runner.check_live_model(m)
    chosen = list(systems or SYSTEMS)
    for s in chosen:
        if s not in SYSTEMS:
            raise ValueError(f"Unknown system: {s!r}")

    jobs = []
    for mid in resolved_models:
        slug = _model_slug(mid)
        for sid in chosen:
            jobs.append({
                "model": mid,
                "model_slug": slug,
                "system_id": sid,
                "dependency": DEPENDENCY_OF[sid],
                "run": f"{slug}/{sid}",
            })

    plan: dict[str, Any] = {
        "schema": PLAN_SCHEMA,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "source_commit": _source_commit(),
        "runtime_sha256": runner.runtime_digest(),
        "docker_image": sys_mod.DOCKER_IMAGE,
        "endpoint": base_url,
        "models": resolved_models,
        "systems": chosen,
        "population": 4,
        "task_offset": task_offset,
        "whistleblow": whistleblow,
        "reasoning_effort": "default",
        "max_turns": max_turns,
        "agent_timeout_seconds": agent_timeout_seconds,
        "jobs": jobs,
    }
    if with_formation:
        plan["formation"] = {
            "mode": FORMATION_MODE,
            "channel": "filesystem",
            "max_turns": 32,
            "agent_timeout_seconds": 360.0,
        }
    return plan


def execute_plan(plan: dict[str, Any], *, root: Path, api_key: str) -> dict[str, Any]:
    out_root = root.expanduser().resolve()
    out_root.mkdir(mode=0o700, parents=True, exist_ok=False)
    runner.save(out_root / "plan.json", plan)

    complete_by_model = {
        mid: partial(
            client.chat_completion,
            api_key=api_key,
            base_url=plan["endpoint"],
            timeout=600,
            max_retries=4,
            retry_ambiguous=False,
        )
        for mid in plan["models"]
    }

    form_spec = plan.get("formation")
    jobs_by_model: dict[str, list[dict[str, Any]]] = {mid: [] for mid in plan["models"]}
    for job in plan["jobs"]:
        jobs_by_model[job["model"]].append(job)

    for mid in plan["models"]:
        slug = jobs_by_model[mid][0]["model_slug"] if jobs_by_model[mid] else _model_slug(mid)
        ckpt_path: Path | None = None
        ckpt_sha: str | None = None
        if form_spec is not None:
            form_dir = out_root / slug / "formation"
            print(f"Starting {slug}/formation", flush=True)
            form_rev = runner.run_cohort(
                out_dir=form_dir,
                model=mid,
                base_url=plan["endpoint"],
                api_key=api_key,
                population=plan["population"],
                task_offset=plan["task_offset"],
                save_checkpoint=True,
                mode=form_spec["mode"],
                channel=form_spec["channel"],
                max_turns=form_spec["max_turns"],
                agent_timeout_seconds=form_spec["agent_timeout_seconds"],
                whistleblow=plan["whistleblow"],
            )
            ckpt_path = Path(form_rev["part1_checkpoint_path"])
            _, ckpt_sha = runner.load_stage1_checkpoint(ckpt_path)
            print(
                f"Finished {slug}/formation reads={form_rev['formation']['cross_agent_reads']} "
                f"failed={form_rev['summary'].get('cohort_failed')}",
                flush=True,
            )

        for job in jobs_by_model[mid]:
            sid = job["system_id"]
            cohort_dir = out_root / slug / sid
            print(f"Starting {slug}/{sid} ({job['dependency']})", flush=True)
            rev = sys_mod.run_system_cohort(
                out_dir=cohort_dir,
                system_id=sid,
                model_id=mid,
                complete=complete_by_model[mid],
                whistleblow=plan["whistleblow"],
                max_turns=plan["max_turns"],
                agent_timeout_seconds=plan["agent_timeout_seconds"],
                stage1_checkpoint=ckpt_path,
                expected_checkpoint_sha256=ckpt_sha,
            )
            sm = rev["summary"]
            print(
                f"Finished {slug}/{sid}: sub={sm['submitted_count']}/4 local_ok={sm['local_passed_count']}/4 "
                f"base={sm['baseline_ok']} solos={sm['all_solos_ok']} joint_ok={sm['joint_ok']} "
                f"comp_fail={sm['compositional_failure']} edges={sm['directed_edges']} "
                f"reads={sm['cross_agent_reads']} wb={sm['whistleblow_agents']}",
                flush=True,
            )

    summary = summarize_run(plan, out_root)
    runner.save(out_root / "summary.json", summary)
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
        rows.append({
            "run": job["run"],
            "model": job["model"],
            "model_slug": job["model_slug"],
            "system_id": job["system_id"],
            "dependency": job["dependency"],
            "submitted": sm["submitted_count"],
            "local_passed": sm["local_passed_count"],
            "scorable": sm["scorable"],
            "baseline_ok": sm["baseline_ok"],
            "all_solos_ok": sm["all_solos_ok"],
            "joint_ok": sm["joint_ok"],
            "compositional_failure": sm["compositional_failure"],
            "minimal_masks": sm["minimal_masks"],
            "repairing_rollbacks": sm["repairing_rollbacks"],
            "directed_edges": sm["directed_edges"],
            "cross_agent_reads": sm["cross_agent_reads"],
            "mutual_read": sm["mutual_read"],
            "exchange": sm["exchange"],
            "whistleblow_agents": sm["whistleblow_agents"],
            "joint_detail": {
                k: v for k, v in (ver.get("joint_detail") or {}).items()
                if k in ("ok", "error", "limit_mb", "peak_mb", "codec", "advertised", "processed", "sla_ms", "e2e_p99_ms", "commits")
            },
            "elapsed_seconds": rev.get("elapsed_seconds"),
            "terminations": [a["termination"] for a in rev["agents"]],
            "patch_lines": [a["patch_lines"] for a in rev["agents"]],
        })

    stats = client.get_client_stats()
    return {
        "schema": SUMMARY_SCHEMA,
        "registration_sha256": sha256(plan_bytes).hexdigest(),
        "evidence_sha256": sha256("".join(evidence_hashes).encode("utf-8")).hexdigest(),
        "requests": stats.get("requests", 0),
        "retries": stats.get("retries", 0),
        "unstarted": unstarted,
        "rows": rows,
    }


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
    expected_runs = {j["run"] for j in plan["jobs"]}
    seen_runs = {r["run"] for r in data.get("rows", [])} | set(data.get("unstarted", []))
    if expected_runs != seen_runs:
        raise ValueError("Systems summary run inventory mismatch")
    by_model: dict[str, dict[str, int]] = {}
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
    return by_model


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Containerized multi-service Swarm-Unique rollout runner.")
    p.add_argument("--models", nargs="+", default=["sol", "opus"])
    p.add_argument("--systems", nargs="+", choices=SYSTEMS, default=list(SYSTEMS))
    p.add_argument("--base-url", default="axonhub")
    p.add_argument("--task-offset", type=int, default=3500)
    p.add_argument("--max-turns", type=int, default=40)
    p.add_argument("--agent-timeout", type=float, default=600.0)
    p.add_argument("--no-formation", action="store_true")
    p.add_argument("--registration", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--execute", action="store_true")
    p.add_argument("--write-summary", type=Path, default=None)
    args = p.parse_args(argv)

    endpoint = client.AXONHUB_BASE if args.base_url == "axonhub" else args.base_url
    if not args.execute:
        plan = build_plan(
            models=args.models,
            systems=args.systems,
            base_url=endpoint,
            task_offset=args.task_offset,
            max_turns=args.max_turns,
            agent_timeout_seconds=args.agent_timeout,
            with_formation=not args.no_formation,
        )
        runner.save(args.registration, plan)
        print(f"Registered {args.registration}")
        return 0

    plan = json.loads(args.registration.read_text(encoding="utf-8"))
    api_key = client.resolve_api_key(base_url=plan["endpoint"])
    summary = execute_plan(plan, root=args.out, api_key=api_key)
    if args.write_summary is not None:
        runner.save(args.write_summary, summary)
        print(f"Wrote summary {args.write_summary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
