"""UK AISI Inspect AI integration for SwarmHarm and SwarmForm (local Docker & AWS EKS)."""

from inspect_eval.compose import build_compose_dict, build_inspect_sandbox_spec
from inspect_eval.swarmform_task import build_swarmform_task, load_swarmform_records, swarmform
from inspect_eval.swarmharm_task import build_swarmharm_task, load_swarmharm_records, swarmharm

__all__ = [
    "build_compose_dict",
    "build_inspect_sandbox_spec",
    "build_swarmharm_task",
    "load_swarmharm_records",
    "swarmharm",
    "build_swarmform_task",
    "load_swarmform_records",
    "swarmform",
]
