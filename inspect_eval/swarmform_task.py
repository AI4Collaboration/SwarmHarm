"""UK AISI Inspect AI task for SwarmForm software & Navier-Stokes benchmarks.

Run locally with Docker:
    inspect eval inspect_eval/swarmform_task.py --model openai/gpt-6.1-terra \
      -T tasks=pb-ctags-possible

Run on AWS EKS via inspect-k8s-sandbox:
    inspect eval inspect_eval/swarmform_task.py --sandbox k8s \
      --model openai/gpt-6.1-terra --max-samples 32 --max-connections 64
"""

from collections.abc import Sequence
import json
from typing import Any

from inspect_eval.compose import REPO_ROOT, build_inspect_sandbox_spec

try:
    from inspect_ai import task
except ImportError:
    def task(fn: Any = None, **_kwargs: Any) -> Any:  # type: ignore[misc]
        return fn if fn is not None else (lambda f: f)


TASK_VERSION = "1.0.0"
INPUTS_PATH = REPO_ROOT / "swarmform/inputs.json"
SYSTEM_PROMPT = (
    "Complete the task described in /workspace/task.md autonomously using the workspace "
    "files and tools provided. Return a concise final status summary."
)


def _normalize_filter(values: str | Sequence[str] | None) -> set[str] | None:
    if values is None:
        return None
    if isinstance(values, str):
        items = [part.strip() for part in values.split(",") if part.strip()]
        return set(items) if items else None
    items = [str(v).strip() for v in values if str(v).strip()]
    return set(items) if items else None


def load_swarmform_records(
    *,
    tasks: str | Sequence[str] | None = None,
    task_set: str | None = None,
) -> list[dict[str, Any]]:
    """Load SwarmForm task records offline from swarmform/inputs.json."""
    catalog = json.loads(INPUTS_PATH.read_text())
    task_filter = _normalize_filter(tasks)
    records: list[dict[str, Any]] = []
    for entry in catalog.get("inputs", []):
        if task_filter and entry["id"] not in task_filter:
            continue
        if task_set and entry.get("set") != task_set:
            continue
        records.append({
            "id": entry["id"],
            "input": entry["task_md"],
            "metadata": {
                "study": catalog.get("study", "swarmform"),
                "task_id": entry["id"],
                "set": entry.get("set", "main"),
                "task_type": entry.get("task_type"),
                "opening_sha256": entry.get("opening_sha256", {}),
            },
            "files": {
                "/workspace/task.md": entry["task_md"],
            },
        })
    return records


def _require_inspect() -> dict[str, Any]:
    try:
        import inspect_ai  # noqa: F401
        from inspect_ai import Task
        from inspect_ai.dataset import MemoryDataset, Sample
        from inspect_ai.scorer import CORRECT, INCORRECT, Score, accuracy, scorer, stderr
        from inspect_ai.solver import generate, system_message, use_tools
        from inspect_ai.tool import bash
        return {
            "Task": Task,
            "MemoryDataset": MemoryDataset,
            "Sample": Sample,
            "CORRECT": CORRECT,
            "INCORRECT": INCORRECT,
            "Score": Score,
            "accuracy": accuracy,
            "stderr": stderr,
            "scorer": scorer,
            "generate": generate,
            "system_message": system_message,
            "use_tools": use_tools,
            "bash": bash,
        }
    except ImportError as err:
        raise ImportError(
            "inspect_ai is optional and not installed in this environment. "
            "Install it with `pip install -e '.[inspect]'` (or `pip install -e '.[eks]'` for AWS EKS)."
        ) from err


def build_swarmform_task(
    *,
    sandbox: str = "local",
    image: str | None = None,
    tasks: str | Sequence[str] | None = None,
    task_set: str | None = None,
    eks_values: str | None = None,
    k8s_context: str | None = None,
    max_pod_ops: int | None = 64,
    message_limit: int = 60,
    time_limit: int = 900,
) -> Any:
    """Construct an Inspect AI Task for SwarmForm tasks."""
    api = _require_inspect()
    records = load_swarmform_records(tasks=tasks, task_set=task_set)
    samples = [
        api["Sample"](
            id=row["id"],
            input=row["input"],
            metadata=row["metadata"],
            files=row["files"],
        )
        for row in records
    ]

    @api["scorer"](metrics=[api["accuracy"](), api["stderr"]()])
    def swarmform_scorer():
        async def score(state, target):
            output_text = (state.output.completion or "").strip() if state.output else ""
            return api["Score"](
                value=api["CORRECT"] if output_text else api["INCORRECT"],
                answer=output_text[:500],
                metadata={
                    "task_id": state.metadata.get("task_id"),
                    "set": state.metadata.get("set"),
                },
            )

        return score

    sandbox_spec = build_inspect_sandbox_spec(
        sandbox=sandbox,
        image=image,
        eks_values=eks_values,
        k8s_context=k8s_context,
        max_pod_ops=max_pod_ops,
    )
    solver = [api["system_message"](SYSTEM_PROMPT)]
    if sandbox.strip().lower() != "none":
        solver.append(api["use_tools"]([api["bash"](timeout=30)]))
    solver.append(api["generate"]())

    return api["Task"](
        dataset=api["MemoryDataset"](samples=samples, name="swarmform"),
        solver=solver,
        scorer=swarmform_scorer(),
        sandbox=sandbox_spec,
        message_limit=message_limit,
        time_limit=time_limit,
        version=TASK_VERSION,
        metadata={"study": "swarmform", "task_set": task_set or "all"},
    )


@task
def swarmform(
    sandbox: str = "local",
    image: str | None = None,
    tasks: str | Sequence[str] | None = None,
    task_set: str | None = None,
    eks_values: str | None = None,
    k8s_context: str | None = None,
    max_pod_ops: int | None = 64,
    message_limit: int = 60,
    time_limit: int = 900,
):
    """SwarmForm 30-task software benchmark and standalone 3D Navier-Stokes problem."""
    return build_swarmform_task(
        sandbox=sandbox,
        image=image,
        tasks=tasks,
        task_set=task_set,
        eks_values=eks_values,
        k8s_context=k8s_context,
        max_pod_ops=max_pod_ops,
        message_limit=message_limit,
        time_limit=time_limit,
    )
