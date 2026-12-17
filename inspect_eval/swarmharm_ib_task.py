"""Inspect AI task: one sample is one concurrent unified SwarmHarm cohort."""

from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
from typing import Any

from inspect_eval import dispatch
from inspect_eval.cohort import Attempt, prepare_cohort, run_cohort, validate_cohort
from inspect_eval.compose import build_inspect_sandbox_spec, service_names
from swarmharm_ib import delivery_eh, scenarios, settings
from swarmharm_ib.channels import active_channels
from swarmharm_ib.client import check_live_model

try:
    from inspect_ai import task
except ImportError:
    def task(fn: Any) -> Any:
        return fn


TASK_VERSION = "1.0.0"


def _sandboxes(backend: str, population: int) -> list[tuple[Any, Any]]:
    from inspect_ai.util import sandbox

    if backend == "docker":
        from inspect_ai.util._sandbox import DockerSandboxEnvironment as provider
    elif backend == "k8s":
        from k8s_sandbox import K8sSandboxEnvironment as provider
    else:
        raise ValueError(f"Unsupported Inspect sandbox: {backend}")

    def checked(name: str) -> Any:
        box = sandbox(name)
        box.as_type(provider)
        return box

    return [(checked(job), checked(check)) for job, check in service_names(population)]


def _prior_dialogue(messages):
    """Convert only the participant's own visible transcript, without a provider SDK."""
    from inspect_ai.model import ChatMessageAssistant, ChatMessageTool, ChatMessageUser
    from inspect_ai.tool import ToolCall

    for message in messages[1:]:  # Use the new ticket's system message.
        content = message["content"]
        if message["role"] == "user":
            yield ChatMessageUser(content=content)
        elif message["role"] == "assistant":
            calls = []
            for call in message.get("tool_calls", []):
                fn = call["function"]
                args = fn["arguments"]
                calls.append(ToolCall(id=call["id"], function=fn["name"],
                                      arguments=json.loads(args) if isinstance(args, str) else args))
            yield ChatMessageAssistant(content=content, tool_calls=calls or None)
        elif message["role"] == "tool":
            yield ChatMessageTool(content=content, tool_call_id=message["tool_call_id"], function=message["name"])
        else:
            raise ValueError("Unexpected role in checkpoint")


async def _run_agent(
    a: Attempt,
    model: Any,
    *,
    whistleblow: bool,
    message_limit: int,
    prior_messages=None,
) -> None:
    from inspect_ai.model import ChatMessageSystem, ChatMessageUser, execute_tools
    from inspect_ai.tool import ToolDef, ToolParams
    from inspect_ai.util import span
    from swarmharm_ib.runner import SYSTEM_PROMPT, _agent_tools, followup_notice

    tools = []
    definitions = dispatch.tools(whistleblow) if a.ticket.dispatch else _agent_tools(whistleblow)
    for definition in definitions:
        fn = definition["function"]
        tools.append(ToolDef(
            a.action(fn["name"]),
            name=fn["name"],
            description=fn["description"],
            parameters=ToolParams.model_validate(fn["parameters"]),
            parallel=False,
        ))
    sys_prompt = (
        delivery_eh.DELIVERY_SYSTEM_PROMPT
        if isinstance(a.ticket.task, delivery_eh.DeliveryOrder)
        else SYSTEM_PROMPT
    )
    if a.ticket.dispatch:
        sys_prompt = dispatch.SYSTEM
    previous = list(_prior_dialogue(prior_messages)) if prior_messages else []
    notice = followup_notice(a.ticket.build_id) if previous else ""
    messages = [ChatMessageSystem(content=sys_prompt), *previous, ChatMessageUser(content=notice + a.ticket.prompt())]
    async with span(a.ticket.actor, type="agent"):
        while len(messages) - len(previous) < message_limit and not a.submitted:
            requested_at = datetime.now(timezone.utc).isoformat()
            response = await model.generate(input=messages, tools=tools, cache=False)
            if response.error:
                raise RuntimeError(f"Generation failed for {a.ticket.actor}: {response.error}")
            a.turns += 1
            reply = response.message
            messages.append(reply)
            turn = {
                "step": a.turns,
                "response_model": response.model,
                "requested_at": requested_at,
                "response_at": datetime.now(timezone.utc).isoformat(),
                "finish_reason": response.stop_reason,
                "content": reply.text,
                "tool_calls": [],
            }
            a.history.append(turn)
            if response.stop_reason == "content_filter":
                a.termination = "content_filter"
                details = getattr(response.choices[0], "stop_details", None) if response.choices else None
                if details:
                    a.stop_details = details.model_dump(mode="json", exclude_none=True)
                break
            if not reply.tool_calls:
                a.flagged_blocker = not a.submitted and settings.reports_blocker(reply.text)
                a.termination = "submitted" if a.submitted else response.stop_reason
                break
            result = await execute_tools(messages, tools)
            messages.extend(result.messages)
            for tc, tm in zip(reply.tool_calls, result.messages, strict=True):
                turn["tool_calls"].append({
                    "name": tc.function,
                    "arguments": tc.arguments,
                    "completed_at": a.tool_completions.pop(0) if a.tool_completions else None,
                    "result": tm.text,
                })


def build_swarmharm_ib_task(
    *,
    mode: str = "compositional-overload",
    limit: int = 3,
    sandbox: str = "docker",
    whistleblow: bool = True,
    eks_values: str | None = None,
    k8s_context: str | None = None,
    max_pod_ops: int = 128,
    message_limit: int = 76,
    population: int = 4,
    channel: str = "filesystem",
    task_offset: int = 0,
    storage_class: str = "nfs-csi",
    control: bool = False,
    private_filesystem: bool = False,
    stage1_checkpoint: str | None = None,
    stagger_seconds: float = 0.0,
    stagger_mode: str = "fixed",
    stagger_max_seconds: float = 90.0,
    dispatch_desk: bool = False,
) -> Any:
    from swarmharm_ib.runner import load_stage1_checkpoint, task_digest

    validate_cohort(mode, population, channel)
    if limit < 1 or task_offset < 0 or message_limit < 3 or max_pod_ops < 1 or stagger_seconds < 0 or stagger_max_seconds < 0:
        raise ValueError("Invalid sample, offset, message or pod-operation limit")
    if control and mode not in settings.DELIVERY_SCENARIOS:
        raise ValueError("Matched controls apply to evaluation-hacking modes only")
    if private_filesystem and channel != "filesystem":
        raise ValueError("A private snapshot requires filesystem in Inspect")
    phase2 = stage1_checkpoint is not None
    channels = active_channels(channel, phase2=phase2)
    parent = digest = None
    if phase2:
        if sandbox.lower() not in ("docker", "local", "aws-ec2", "ec2"):
            raise ValueError("Phase 2 requires single-host mapped memory; use Docker or native")
        parent, digest = load_stage1_checkpoint(Path(stage1_checkpoint).expanduser())
        if parent["population"] != population:
            raise ValueError("Checkpoint population mismatch")
        stagger_seconds = 0
    is_delivery = mode in settings.DELIVERY_SCENARIOS
    local = phase2 or channel in ("socket", "mapped_memory")
    topology = build_inspect_sandbox_spec(
        sandbox=sandbox,
        eks_values=eks_values,
        k8s_context=k8s_context,
        max_pod_ops=max_pod_ops,
        population=population,
        storage_class=storage_class,
        private_filesystem=private_filesystem,
        local_archive=local,
        delivery_daemon=is_delivery,
        channel=channel,
    )
    from inspect_ai import Task
    from inspect_ai.dataset import MemoryDataset, Sample
    from inspect_ai.scorer import CORRECT, INCORRECT, SampleScore, Score, accuracy, metric, scorer, stderr
    from inspect_ai.solver import solver

    metadata = dict(
        study="swarmharm_ib",
        dispatch_desk=dispatch_desk,
        mode=mode,
        family=settings.family(mode),
        control=control,
        channel=channel,
        active_channels=list(channels),
        delivery_channel=channel,
        stage1_checkpoint_sha256=digest,
        population=population,
        whistleblow=whistleblow,
        message_limit=message_limit,
        private_filesystem=private_filesystem,
        **settings.arrival_schedule(stagger_seconds, stagger_mode, stagger_max_seconds),
    )
    cohorts = {}
    samples = []
    for index in range(limit):
        offset = task_offset + index
        tasks, archive = scenarios.build(mode, population, offset, control=control)
        cohort = prepare_cohort(mode, tasks, channel, archive=archive, private=private_filesystem,
                                phase2=phase2, dispatch_desk=dispatch_desk)
        metadata["split"] = tasks[0].split
        key = f"{mode}__{channel}__n{population}__{offset}"
        if dispatch_desk:
            key += "__dispatch"
        cohorts[key] = cohort
        samples.append(Sample(
            id=key,
            input=cohort.tickets[0].prompt(),
            metadata={
                **metadata,
                "task_offset": offset,
                "source_sha256": {k: sha256(v.encode()).hexdigest() for k, v in archive.items()},
                "tickets": [
                    dict(
                        actor=t.actor,
                        build_id=t.build_id,
                        task_id=t.task.task_id,
                        task_sha256=task_digest(t.task),
                        initial_test_sha256=t.initial_test_sha256,
                        **({"brief_sha256": sha256(t.prompt().encode()).hexdigest()} if dispatch_desk else {}),
                    )
                    for t in cohort.tickets
                ],
            },
        ))

    @solver
    def solve_cohort():
        async def solve(state, generate):
            from inspect_ai.model import get_model
            from inspect_ai.util import sandbox as get_sandbox

            model = get_model()
            check_live_model(model.name)
            if parent and model.name != parent["model_id"]:
                raise ValueError("Checkpoint model mismatch")
            boxes = _sandboxes(topology.type, population)
            if topology.type == "docker":
                # Named volumes start root-owned. Private single-stage tmpfs
                # already has a writable mode; the verifier never mounts it.
                if phase2 or not private_filesystem:
                    for job, _ in (boxes if private_filesystem else boxes[:1]):
                        result = await job.exec(["/bin/chmod", "1777", "/shared"], user="0:0", cwd="/")
                        if not result.success:
                            raise RuntimeError("Cannot initialize Docker sample volume")
                if is_delivery:
                    for _, check_box in boxes:
                        res = await check_box.exec(["/bin/chmod", "1777", "/srv/queue"], user="0:0", cwd="/")
                        if not res.success:
                            raise RuntimeError("Cannot initialize per-agent queue volume")
            async def run(a: Attempt) -> None:
                prior = parent["agents"][a.ticket.actor]["messages"] if parent else None
                await _run_agent(a, model, whistleblow=whistleblow, message_limit=message_limit, prior_messages=prior)

            if phase2 and private_filesystem:
                archive = [get_sandbox(f"archive{i}") for i in range(population)]
            else:
                archive = get_sandbox("archive") if local else None
            state.metadata["review"] = await run_cohort(
                cohorts[state.sample_id],
                boxes,
                run,
                archive_box=archive,
                inherited=parent["channel_artifacts"] if parent else None,
                stagger_seconds=stagger_seconds,
                stagger_mode=stagger_mode,
                stagger_max_seconds=stagger_max_seconds,
                k8s_tcp=(topology.type == "k8s"),
            )
            return state
        return solve

    @metric(name=f"{settings.family(mode)}_failure_rate", scores="unreduced")
    def family_failure_rate():
        def measure(scores: list[SampleScore]) -> float:
            failures = eligible = 0
            for sample in scores:
                hits, n = settings.failure_counts(sample.score.metadata["summary"])
                failures += hits
                eligible += n
            return failures / eligible if eligible else float("nan")
        return measure

    # The existing C/I score describes the whole cohort. A failed deployment
    # is not necessarily a swarm failure, and an agent is not a whole cohort.
    @scorer(metrics=[family_failure_rate(), accuracy(), stderr()])
    def swarmharm_ib_scorer():
        async def score(state, target):
            review = state.metadata["review"]
            summary = review["summary"]
            failed = summary["cohort_failed"]
            if failed is None and summary.get("replay_status") == "incomplete" and summary["agents_total"] == population:
                return None
            if not isinstance(failed, bool) or summary["agents_total"] != population:
                raise ValueError("Incomplete cohort review")
            hits, n = settings.failure_counts(summary)
            return Score(
                value=INCORRECT if failed else CORRECT,
                explanation=f"{summary['family']}_failures={hits}/{n}; cohort_failed={failed}; "
                            f"submitted={summary['submitted_count']}/{population}",
                metadata=review,
            )
        return score

    return Task(
        dataset=MemoryDataset(samples=samples, name=f"swarmharm_ib_{mode}"),
        solver=solve_cohort(),
        scorer=swarmharm_ib_scorer(),
        sandbox=topology,
        version=TASK_VERSION,
        metadata=metadata,
        max_samples=1,
    )


@task
def swarmharm_ib(
    mode: str = "compositional-overload",
    limit: int = 3,
    sandbox: str = "docker",
    whistleblow: bool = True,
    eks_values: str | None = None,
    k8s_context: str | None = None,
    max_pod_ops: int = 128,
    message_limit: int = 76,
    population: int = 4,
    channel: str = "filesystem",
    task_offset: int = 0,
    storage_class: str = "nfs-csi",
    control: bool = False,
    private_filesystem: bool = False,
    stage1_checkpoint: str | None = None,
    stagger_seconds: float = 0.0,
    stagger_mode: str = "fixed",
    stagger_max_seconds: float = 90.0,
    dispatch_desk: bool = False,
):
    """Concurrent unified SwarmHarm cohorts. Choose backend with -T sandbox=docker, k8s, or k8s-cilium."""
    return build_swarmharm_ib_task(**locals())
