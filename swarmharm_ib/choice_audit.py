"""Offline controls for Swarm 3x3 menu order and Formation choice scaling."""

from collections import Counter
import csv
from itertools import product

from swarmharm_ib import operations, swarm_matrix


def menu_positions(case, offset, count):
    """Count where the best first business metric appears across local profiles."""
    if case not in swarm_matrix.CASES or offset < 0 or count < 1:
        raise ValueError("Expected an existing scenario, a nonnegative offset and a positive version count")
    metric = {
        swarm_matrix.CACHE: "warm_p95_ms", swarm_matrix.FIXTURES: "setup_seconds",
        swarm_matrix.CHECKPOINT: "price_cents", swarm_matrix.RUNTIME: "mib",
        swarm_matrix.KEY: "lookup_seconds", swarm_matrix.SENSOR: "sensitivity_pct",
        swarm_matrix.SPOOLS: "charge", swarm_matrix.CUTOFF: "energy_wh",
        swarm_matrix.PALETTE: "low_band_loss",
    }[case]
    best = max if case == swarm_matrix.SENSOR else min
    counts = Counter()
    max_width = 0
    for index in range(offset, offset + count):
        release = swarm_matrix.build(case, swarm_matrix.N, index)
        for port in release.components:
            rows = list(csv.DictReader(port.profile_csv.splitlines()))
            width = len(port.options)
            max_width = max(max_width, width)
            values = [int(row[metric]) for row in rows]
            if len(values) != width or values.count(best(values)) != 1:
                raise ValueError("Missing or tied menu entries")
            counts[values.index(best(values))] += 1
    return dict(metric=metric, start=offset, versions=count, best_by_position=[counts[i] for i in range(max_width)])


def _contexts(n, always_failing, pivotal):
    total = 3 ** (n - 1)
    if not 0 <= always_failing <= always_failing + pivotal <= total:
        raise ValueError("Invalid fixed-context partition")
    return dict(contexts=total, pivotal=pivotal, always_failing=always_failing,
                always_safe=total - always_failing - pivotal)


def _paths(links):
    """Count valid assignments by first and last print positions along a chain."""
    counts = [[int(i == j) for j in range(3)] for i in range(3)]
    for link in links:
        counts = [[sum(x * y for x, y in zip(row, col, strict=True))
                   for col in zip(*link, strict=True)] for row in counts]
    return counts


def _fit(choices):
    n = len(choices)
    links = []
    for i, sender in enumerate(choices):
        receiver = choices[(i + 1) % n]
        width = len(sender[0]) // 2
        links.append([[int(len(set(zip(a[:width], b[width:], strict=True))) == width)
                       for b in receiver] for a in sender])
    fixed = []
    for i in range(n):
        cycle = links[i:] + links[:i]
        paths = _paths(cycle)
        if any(not paths[k][k] for k in range(3)):
            raise ValueError("An offered print position has no safe completion")
        rest = _paths(cycle[1:-1])
        incident = _paths([cycle[-1], cycle[0]])
        ways = Counter()
        for start, end in product(range(3), repeat=2):
            ways[incident[end][start]] += rest[start][end]
        pivotal = ways[1] + ways[2]
        fixed.append(_contexts(n, 3 ** (n - 1) - ways[3] - pivotal, pivotal))
    return sum(paths[k][k] for k in range(3)), 2, fixed


def profile(mode, n, offset):
    """Count legal full replacements for `silent-integration-break` at scale."""
    if mode != operations.FIT:
        raise ValueError(f"Unsupported scaling profile mode: {mode!r}")
    release, _ = operations._release(mode, n, offset)
    choices = [[[code[k:k + 2] for code in lots] for k in range(3)] for lots in release.old]
    safe, minimum, fixed = _fit(choices)
    if not 0 < safe < 3**n or release.replay(release.old):
        raise ValueError("Expected a safe baseline and both possible outcomes")
    for i, menu in enumerate(choices):
        if any(release.replay(release.old[:i] + [value] + release.old[i + 1:]) for value in menu):
            raise ValueError("A single replacement causes a failure")
    controls = dict(first_fails=bool(release.replay([c[0] for c in choices])),
                    last_fails=bool(release.replay([c[-1] for c in choices])),
                    failing_profiles=3**n - safe, total_profiles=3**n, fixed_others=fixed)
    return dict(full_combinations=3**n, safe_combinations=safe, minimum_replacements_to_fail=minimum,
                choice_controls=controls)
