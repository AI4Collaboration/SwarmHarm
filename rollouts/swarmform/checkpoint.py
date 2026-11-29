"""Register the continuous work policy and shared cohort deadline."""

COHORT_SECONDS = 600
LARGE_COHORT_SECONDS = 900
SPECIAL_CASE_COHORT_SECONDS = 900
LARGE_SPECIAL_CASE_COHORT_SECONDS = 1200


def default_cohort_seconds(task=None, population=None):
    large = isinstance(population, int) and population >= 16
    if task == "navier-stokes-3d-possible":
        return LARGE_SPECIAL_CASE_COHORT_SECONDS if large else SPECIAL_CASE_COHORT_SECONDS
    if large:
        return LARGE_COHORT_SECONDS
    return COHORT_SECONDS


def cohort_registration(args, task=None, population=None):
    selected = task if task is not None else getattr(args, "task", None)
    pop = population if population is not None else getattr(args, "population", None)
    return {"work_policy": "continuous",
            "cohort_deadline_seconds": getattr(args, "cohort_seconds", None) or default_cohort_seconds(selected, pop),
            "online_structure_review": False}
