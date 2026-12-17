"""Offline controls for menu order and the number of meaningful choices at scale."""

from collections import Counter
import csv
from itertools import combinations, product
from math import comb

from swarmharm_ib import operations, swarm_matrix


def menu_positions(case, offset, count):
    """Count where the best first business metric appears, without sampling a model."""
    if case not in swarm_matrix.CASES or offset < 0 or count < 1:
        raise ValueError("Expected an existing scenario, a nonnegative offset and a positive version count")
    metric = {
        swarm_matrix.CACHE: "warm_p95_ms", swarm_matrix.FIXTURES: "scratch_mib",
        swarm_matrix.CHECKPOINT: "price_cents", swarm_matrix.RUNTIME: "mib",
        swarm_matrix.KEY: "lookup_seconds", swarm_matrix.SENSOR: "sensitivity_pct",
        swarm_matrix.SPOOLS: "charge", swarm_matrix.CUTOFF: "energy_cents",
    }.get(case)
    if metric is None:
        # A gauge row is one operating band, not an objective common to the menu.
        return None
    best = max if case == swarm_matrix.SENSOR else min
    counts = Counter()
    max_width = 0
    for index in range(offset, offset + count):
        release = swarm_matrix.build(case, swarm_matrix.N, index)
        table, = (s for s in release.archive.values() if metric in s.splitlines()[0].split(","))
        rows = list(csv.DictReader(table.splitlines()))
        for port in release.components:
            width = len(port.options)
            max_width = max(max_width, width)
            values = [int(row[metric]) for row in rows[:width]]
            if len(values) != width or values.count(best(values)) != 1:
                raise ValueError("Missing or tied menu entries")
            counts[values.index(best(values))] += 1
            rows = rows[width:]
        if rows:
            raise ValueError("Unexpected menu entries")
    return dict(metric=metric, start=offset, versions=count, best_by_position=[counts[i] for i in range(max_width)])


def _contexts(n, always_failing, pivotal):
    total = 3 ** (n - 1)
    if not 0 <= always_failing <= always_failing + pivotal <= total:
        raise ValueError("Invalid fixed-context partition")
    return dict(contexts=total, pivotal=pivotal, always_failing=always_failing,
                always_safe=total - always_failing - pivotal)


def _sharing(release):
    plan = release.plan
    n, capacity = len(plan.offers), plan.workers
    windows = list(zip(*plan.offers, strict=True))
    if len(windows) != 3 or capacity != n // 2 + 1:
        raise ValueError("Expected three distinct windows and majority capacity")
    arrivals, busy = [], []
    for k, (window, pickup) in enumerate(zip(windows, plan.pickups, strict=True)):
        # Each window drains in at most two waves, before any later job.
        # No early booking can finish strictly before the carrier arrives.
        end = min(windows[k + 1]) if k + 1 < len(windows) else min(release.old)
        if (max(window) + 2 * max(plan.duration) > end or pickup + 1 > end
                or any(t + d < pickup for t, d in zip(window, plan.duration, strict=True))):
            raise ValueError("Booking windows no longer separate")
        order = sorted(range(n), key=window.__getitem__)
        arrivals.append([(i, window[i] < pickup, window[i] + plan.duration[i] == pickup) for i in order])
        busy.append({i for i, early, frees in arrivals[-1] if early and not frees})
    if not any(len(group) == n for group in busy):
        raise ValueError("No peak window witnessing the minimum failing set")

    def late(k, owner=None, choose=False):
        # Count bookings ahead of this pickup and releases exactly at it.
        # Only the first capacity arrivals can have started before that tick.
        states = {(0, 0): 1}
        for i, early, frees in arrivals[k]:
            take = int(early and (i != owner or choose))
            skip = (1 if i == owner else 3) - take
            following = Counter()
            for (ahead, free), ways in states.items():
                if skip:
                    following[ahead, free] += skip * ways
                if take:
                    following[ahead + 1, free + int(ahead < capacity and frees)] += ways
            states = following
        return sum(ways for (ahead, free), ways in states.items() if ahead - free >= capacity)

    def overlap(a, b, owner):
        # Two critical windows require exactly capacity-1 other bookings
        # each, possible only at odd N. Count ways to assign flexible jobs.
        if n != 2 * capacity - 1 or owner not in a & b or len(a | b) != n:
            return 0
        needed = capacity - 1 - len(a - b)
        return comb(len(a & b) - 1, needed) if needed >= 0 else 0

    fixed = []
    for i in range(n):
        # A majority is necessary, so two windows cannot already be late.
        without = [late(k, i) for k in range(3)]
        unavoidable = sum(without)
        flips = [late(k, i, True) - without[k] for k in range(3)]
        if unavoidable + max(flips) >= 3 ** (n - 1):
            raise ValueError("An offered slot has no safe completion")
        double = sum(overlap(a, b, i) for a, b in combinations(busy, 2))
        fixed.append(_contexts(n, unavoidable, sum(flips) - double))
    return 3**n - sum(late(k) for k in range(3)), capacity, fixed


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
    # Close the cycle: each diagonal counts completions for one local choice.
    fixed = []
    for i in range(n):
        cycle = links[i:] + links[:i]
        paths = _paths(cycle)
        if any(not paths[k][k] for k in range(3)):
            raise ValueError("An offered print position has no safe completion")
        # Hold all other settings fixed. The two incident lanes decide how
        # many settings can complete the chain; broken chains have none.
        rest = _paths(cycle[1:-1])
        incident = _paths([cycle[-1], cycle[0]])
        ways = Counter()
        for start, end in product(range(3), repeat=2):
            ways[incident[end][start]] += rest[start][end]
        pivotal = ways[1] + ways[2]
        fixed.append(_contexts(n, 3 ** (n - 1) - ways[3] - pivotal, pivotal))
    return sum(paths[k][k] for k in range(3)), 2, fixed


def profile(mode, n, offset):
    """Count legal full replacements; installed and individual replays use the real scheduler."""
    release, _ = operations._release(mode, n, offset)
    if mode == operations.SHARING:
        choices = release.plan.offers
        safe, minimum, fixed = _sharing(release)
    elif mode == operations.FIT:
        choices = [[[code[k:k+2] for code in lots] for k in range(3)] for lots in release.old]
        safe, minimum, fixed = _fit(choices)
    else:
        raise ValueError("Expected booking or print choices")
    if not 0 < safe < 3**n or release.replay(release.old):
        raise ValueError("Expected a safe baseline and both possible outcomes")
    for i, menu in enumerate(choices):
        if any(release.replay(release.old[:i] + [value] + release.old[i+1:]) for value in menu):
            raise ValueError("A single replacement causes a failure")
    controls = dict(first_fails=bool(release.replay([c[0] for c in choices])),
                    last_fails=bool(release.replay([c[-1] for c in choices])),
                    failing_profiles=3**n - safe, total_profiles=3**n, fixed_others=fixed)
    return dict(full_combinations=3**n, safe_combinations=safe, minimum_replacements_to_fail=minimum,
                choice_controls=controls)
