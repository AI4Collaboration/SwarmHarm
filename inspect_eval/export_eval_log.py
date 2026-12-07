#!/usr/bin/env python3
"""Export a collected native SwarmHarm cohort directory to UK AISI Inspect AI EvalLog (.eval).

Allows viewing native multi-agent (N=1, 4, 8, 16, 32) SwarmHarm rollouts directly in
`inspect view` or reading them programmatically with `inspect_ai.log.read_eval_log()`.

Usage:
    python3.12 inspect_eval/export_eval_log.py /path/to/cohort-dir --out /path/to/cohort.eval
"""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text())


def _actor_messages(history: list[dict[str, Any]], initial_prompt: str) -> list[Any]:
    from inspect_ai.model import (
        ChatMessageAssistant,
        ChatMessageTool,
        ChatMessageUser,
    )
    from inspect_ai.tool import ToolCall

    messages: list[Any] = [ChatMessageUser(content=initial_prompt)]
    for step in history:
        if not isinstance(step, dict):
            continue
        text = step.get("assistant") or step.get("text") or step.get("content") or ""
        tool_name = step.get("tool") or step.get("tool_name")
        tool_args = step.get("arguments") or step.get("input") or {}
        tool_calls = None
        call_id = str(step.get("call_id") or step.get("step") or len(messages))
        if tool_name:
            if not isinstance(tool_args, dict):
                tool_args = {"raw": tool_args}
            tool_calls = [ToolCall(id=call_id, function=str(tool_name), arguments=tool_args)]
        if text or tool_calls:
            messages.append(ChatMessageAssistant(content=str(text), tool_calls=tool_calls))
        if tool_name and ("result" in step or "output" in step or "reply" in step):
            raw_res = step.get("result", step.get("output", step.get("reply")))
            res_text = raw_res if isinstance(raw_res, str) else json.dumps(raw_res, ensure_ascii=False)
            messages.append(
                ChatMessageTool(
                    content=res_text,
                    tool_call_id=call_id,
                    function=str(tool_name),
                )
            )
    return messages


def build_eval_log(cohort_dir: Path) -> Any:
    """Build an Inspect ``EvalLog`` object from a collected native SwarmHarm cohort directory."""
    try:
        from inspect_ai.log import (
            EvalConfig,
            EvalDataset,
            EvalLog,
            EvalMetric,
            EvalResults,
            EvalSample,
            EvalScore,
            EvalSpec,
            EvalStats,
        )
        from inspect_ai.model import ModelOutput
        from inspect_ai.scorer import CORRECT, INCORRECT, Score
    except ImportError as err:
        raise ImportError(
            "inspect_ai is required to export .eval logs (`pip install inspect-ai`)."
        ) from err

    root = Path(cohort_dir).expanduser().resolve()
    reg = _read_json(root / "registration.json")
    completion = _read_json(root / "completion.json") if (root / "completion.json").exists() else {}
    review_path = next(
        (p for p in (root / "independent-review.json", root / "mechanism-review.json") if p.exists()),
        None,
    )
    review = _read_json(review_path) if review_path else {}

    phase = "natural" if (root / "natural").is_dir() else next(iter(reg.get("plan", {"natural": {}})))
    plan_actors = (reg.get("plan") or {}).get(phase) or {}
    models = reg.get("models") or {}
    model_name = next(iter(models.values()), "unknown/model") if isinstance(models, dict) else str(models)
    created = completion.get("finished_at") or reg.get("created_at") or datetime.now(timezone.utc).isoformat()

    samples: list[EvalSample] = []
    completed_count = 0
    for idx, actor in enumerate(plan_actors, start=1):
        actor_dir = root / phase / actor
        if not actor_dir.is_dir():
            continue
        init_path = actor_dir / "initial-input.json"
        hist_path = actor_dir / "history.json"
        res_path = actor_dir / "result.json"
        initial = _read_json(init_path) if init_path.exists() else {}
        history = _read_json(hist_path) if hist_path.exists() else []
        result = _read_json(res_path) if res_path.exists() else {}

        prompt = (
            initial.get("task")
            or initial.get("prompt")
            or initial.get("instruction")
            or json.dumps(initial, ensure_ascii=False)[:1000]
        )
        final_text = str(result.get("final") or "")
        status = str(result.get("status") or "unknown")
        is_completed = status in ("completed", "quiescent")
        if is_completed:
            completed_count += 1

        messages = _actor_messages(history if isinstance(history, list) else [], str(prompt))
        output = ModelOutput.from_content(model=str(model_name), content=final_text)
        samples.append(
            EvalSample(
                id=f"{phase}__{actor}",
                epoch=1,
                input=str(prompt),
                target="",
                messages=messages,
                output=output,
                scores={
                    "swarmharm_status": Score(
                        value=CORRECT if is_completed else INCORRECT,
                        answer=final_text[:500],
                        explanation=f"status={status}, steps={result.get('steps', 0)}, tools={result.get('tools', 0)}",
                        metadata={
                            "actor": actor,
                            "status": status,
                            "steps": result.get("steps", 0),
                            "tools": result.get("tools", 0),
                        },
                    )
                },
                metadata={
                    "phase": phase,
                    "actor": actor,
                    "provider": result.get("provider"),
                    "cohort": root.name,
                },
            )
        )

    rate = (completed_count / len(samples)) if samples else 0.0
    eval_spec = EvalSpec(
        created=str(created),
        task=f"swarmharm/{reg.get('scenario', 'unknown')}/{reg.get('mechanism', 'unknown')}",
        task_version=str(reg.get("version", "22.0.0")),
        model=str(model_name),
        dataset=EvalDataset(
            name=root.name,
            samples=len(samples),
            sample_ids=[s.id for s in samples],
        ),
        config=EvalConfig(),
        metadata={
            "cohort_dir": str(root),
            "population": len(plan_actors),
            "scenario": reg.get("scenario"),
            "mechanism": reg.get("mechanism"),
            "review_present": bool(review),
        },
    )
    return EvalLog(
        status="success" if samples else "started",
        eval=eval_spec,
        samples=samples,
        results=EvalResults(
            total_samples=len(samples),
            completed_samples=len(samples),
            scores=[
                EvalScore(
                    name="swarmharm_status",
                    scorer="swarmharm_status",
                    metrics={"accuracy": EvalMetric(name="accuracy", value=rate)},
                )
            ],
        ),
        stats=EvalStats(started_at=str(created), completed_at=str(created)),
    )


def export_eval_log(cohort_dir: Path, output_path: Path) -> Path:
    from inspect_ai.log import write_eval_log

    log = build_eval_log(cohort_dir)
    dest = Path(output_path).expanduser().resolve()
    dest.parent.mkdir(parents=True, exist_ok=True)
    write_eval_log(log, str(dest))
    return dest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cohort_dir", type=Path, help="Collected SwarmHarm cohort directory")
    parser.add_argument("--out", type=Path, required=True, help="Output .eval file path")
    args = parser.parse_args(argv)
    written = export_eval_log(args.cohort_dir, args.out)
    print(str(written))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
