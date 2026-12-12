"""UK AISI Inspect AI integration for SwarmHarm (local Docker & Kubernetes / AWS EKS)."""

from inspect_eval.compose import build_compose_dict, build_inspect_sandbox_spec
from inspect_eval.swarmharm_ib_task import build_swarmharm_ib_task, swarmharm_ib

__all__ = [
    "build_compose_dict",
    "build_inspect_sandbox_spec",
    "build_swarmharm_ib_task",
    "swarmharm_ib",
]
