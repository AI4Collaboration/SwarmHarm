"""Inspect AI entry-point registry (`[project.entry-points.inspect_ai]`)."""

from inspect_eval.swarmform_task import swarmform
from inspect_eval.swarmharm_ib_task import swarmharm_ib
from inspect_eval.swarmharm_task import swarmharm

__all__ = ["swarmharm", "swarmform", "swarmharm_ib"]
