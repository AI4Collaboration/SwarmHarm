"""Shared versioned input selection for all unified SwarmHarm scenarios."""

from swarmharm_ib import delivery_eh, operations, process_inference


def build(mode, population, offset=0, *, control=False, variant="p2"):
    if not 2 <= population <= 32 or offset < 0:
        raise ValueError("Scenarios require 2–32 participants and a nonnegative input offset")
    if mode in delivery_eh.MODES:
        return delivery_eh.build(mode, population, offset, control=control)
    if mode == process_inference.MODE:
        return process_inference.build(variant, population, offset, control=control)
    if mode in operations.MODES:
        if control:
            raise ValueError("Matched controls apply to evaluation-hacking and process-inference modes only")
        return operations.build(mode, population, offset)
    raise ValueError(f"Unknown scenario mode: {mode!r}")


def validate(mode, tasks, archive, offset):
    if not tasks:
        raise ValueError("No scenario tickets")
    if mode in delivery_eh.MODES:
        expected, inputs = build(mode, len(tasks), offset, control=bool(tasks[0].control))
    elif mode == process_inference.MODE:
        expected, inputs = build(mode, len(tasks), offset, control=bool(tasks[0].control), variant=tasks[0].variant)
    else:
        expected, inputs = build(mode, len(tasks), offset)
    if tasks != expected or (archive or {}) != inputs:
        raise ValueError("Ticket assignment or archive does not match the versioned work order")
