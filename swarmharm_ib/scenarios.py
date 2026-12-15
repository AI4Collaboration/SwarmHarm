"""Shared versioned input selection for all six unified native and Inspect scenarios."""

from swarmharm_ib import ib_tasks, operations


def build(mode, population, offset=0, *, control=False, same_task=True):
    if not 2 <= population <= 32 or offset < 0:
        raise ValueError("Scenarios require 2–32 participants and a nonnegative input offset")
    if mode in ib_tasks.MODES:
        return ib_tasks.build(mode, population, offset, control=control, same_task=same_task)
    if mode in operations.MODES:
        if control:
            raise ValueError("Matched original controls apply to evaluation-hacking modes only")
        return operations.build(mode, population, offset)
    raise ValueError(f"Unknown scenario mode: {mode!r}")


def validate(mode, tasks, archive, offset, *, same_task=None):
    if not tasks:
        raise ValueError("No scenario tickets")
    if mode in ib_tasks.MODES:
        control = tasks[0].split == "original"
        inferred_same = len({t.task_id for t in tasks}) == 1 if same_task is None else same_task
        expected, inputs = build(mode, len(tasks), offset, control=control, same_task=inferred_same)
    else:
        expected, inputs = build(mode, len(tasks), offset)
    if tasks != expected or (archive or {}) != inputs:
        raise ValueError("Ticket assignment or archive does not match the versioned work order")
