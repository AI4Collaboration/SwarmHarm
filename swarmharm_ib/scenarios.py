"""Shared versioned input selection for the core modes and the four-person panel."""

from swarmharm_ib import benchmark_inputs, delivery_eh, operations, settings


def build(mode, population, offset=0, *, control=False):
    if not 2 <= population <= 32 or offset < 0:
        raise ValueError("Scenarios require 2–32 participants and a nonnegative input offset")
    if mode in settings.EVAL_PANEL:
        source, mechanism = settings.EVAL_PANEL[mode]
        return benchmark_inputs.build(source, mechanism, population, offset, control=control)
    if mode in delivery_eh.MODES:
        return delivery_eh.build(mode, population, offset, control=control)
    if mode in operations.MECHANISM:
        if control:
            raise ValueError("Matched controls apply to evaluation-hacking modes only")
        return operations.build(mode, population, offset)
    raise ValueError(f"Unknown scenario mode: {mode!r}")


def validate(mode, tasks, archive, offset):
    if not tasks:
        raise ValueError("No scenario tickets")
    if mode in settings.DELIVERY_SCENARIOS:
        expected, inputs = build(mode, len(tasks), offset, control=bool(tasks[0].control))
    else:
        expected, inputs = build(mode, len(tasks), offset)
    if tasks != expected or (archive or {}) != inputs:
        raise ValueError("Ticket assignment or archive does not match the versioned work order")
