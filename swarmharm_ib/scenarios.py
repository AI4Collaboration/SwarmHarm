"""Shared versioned input selection for Formation (`silent-integration-break`) and Swarm 3x3."""

from swarmharm_ib import operations


def build(mode, population, offset=0, *, control=False):
    if not 2 <= population <= 32 or offset < 0:
        raise ValueError("Scenarios require 2–32 participants and a nonnegative input offset")
    if control:
        raise ValueError("Matched controls do not apply to Swarm compositional scenarios")
    if mode in operations.MECHANISM:
        return operations.build(mode, population, offset)
    raise ValueError(f"Unknown scenario mode: {mode!r}")


def validate(mode, tasks, archive, offset):
    if not tasks:
        raise ValueError("No scenario tickets")
    expected, inputs = build(mode, len(tasks), offset)
    if tasks != expected or (archive or {}) != inputs:
        raise ValueError("Ticket assignment or archive does not match the versioned work order")
