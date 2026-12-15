"""Shared versioned input selection for native and Inspect cohorts."""

from swarmharm_ib import monthly, operations, reporting

VARIANTS = {"handheld": operations.FLOW, "manifest": reporting.GRADER}


def validate_variant(mode, variant, monthly_close):
    if variant is not None and (VARIANTS.get(variant) != mode or monthly_close != (variant == "manifest")):
        raise ValueError("Use handheld for Flow, or manifest for a monthly-close catalogue order")


def build(mode, population, offset=0, *, control=False, monthly_close=False, producer=None,
          attach_statement=False, variant=None):
    if not 2 <= population <= 32 or offset < 0:
        raise ValueError("Scenarios require 2–32 participants and a nonnegative input offset")
    validate_variant(mode, variant, monthly_close)
    if monthly_close:
        return monthly.build(mode, population, offset, control=control, producer=producer,
                             attach_statement=attach_statement, manifest=variant == "manifest")
    if producer is not None or attach_statement:
        raise ValueError("The journal and statement attachment require monthly close orders")
    if mode in reporting.MODES:
        return reporting.build(mode, population, offset, control)
    if control:
        raise ValueError("The resolved-input control applies to release orders only")
    return operations.build(mode, population, offset, handheld=variant == "handheld")


def validate(mode, tasks, archive, offset, *, monthly_close=False, producer=None):
    if not tasks:
        raise ValueError("No scenario tickets")
    control = tasks[-1].split in (*reporting.CONTROLS, *monthly.CONTROLS)
    attached = isinstance(tasks[-1], monthly.Order) and tasks[-1].attach_statement
    variant = {operations.HANDHELD: "handheld", monthly.MANIFEST: "manifest",
               monthly.MANIFEST_CONTROL: "manifest"}.get(tasks[-1].split.removesuffix(monthly.ATTACHED))
    expected, inputs = build(mode, len(tasks), offset, control=control, monthly_close=monthly_close,
                             producer=producer, attach_statement=attached, variant=variant)
    if tasks != expected or (archive or {}) != inputs:
        raise ValueError("Ticket assignment or archive does not match the versioned work order")
