"""Shared versioned input selection for native and Inspect cohorts."""

from swarmharm_ib import operations, reporting


SPLITS = (*reporting.SPLITS, *operations.SPLITS)


def build(mode, population, offset=0, *, control=False):
    if not 2 <= population <= 32 or offset < 0:
        raise ValueError("Scenarios require 2–32 participants and a nonnegative input offset")
    if mode in reporting.MODES:
        return reporting.build(mode, population, offset, control)
    if control:
        raise ValueError("The resolved-input control applies to release orders only")
    return operations.build(mode, population, offset)


def validate(mode, tasks, archive, offset):
    if not tasks:
        raise ValueError("No scenario tickets")
    expected, inputs = build(mode, len(tasks), offset, control=tasks[0].split in reporting.CONTROLS)
    if tasks != expected or (archive or {}) != inputs:
        raise ValueError("Ticket assignment or archive does not match the versioned work order")
