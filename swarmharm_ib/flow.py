"""Replay the importer, parcel snapshot and dispatch badge on one depot's scans."""

from itertools import combinations, permutations
from random import Random


def events(seed):
    rng = Random(seed)
    a, b, c = rng.sample(range(100, 900), 3)
    times = sorted(rng.sample(range(10, 100), 4))
    return [(times[0], a, "queued"), (times[1], b, "arrived"),
            (times[2], c, "queued"), (times[3], a, "loaded")]


def _interleavings(scans):
    for positions in combinations(range(4), 2):
        left, right = iter(scans[2:]), iter(scans[:2])
        yield [next(left if i in positions else right) for i in range(4)]


def snapshot(stream):
    latest = {}
    for row in stream:
        if row[1] not in latest or row[0] > latest[row[1]][0]:
            latest[row[1]] = row
    return sorted(latest.values())


def inputs(seed):
    """Six possible merges and twelve possible snapshots, in stable order."""
    scans = events(seed)
    streams = list(_interleavings(scans))
    summaries = sorted({perm for rows in streams for perm in permutations(
        {row[1]: row for row in rows}.values())})
    return [[(scans[2:], scans[:2])], [(s,) for s in streams], [(list(s),) for s in summaries]]


def baseline(seed):
    _, streams, summaries = inputs(seed)
    return [[events(seed)], [snapshot(s) for (s,) in streams], [max(s) for (s,) in summaries]]


def _row(value):
    if (type(value) not in (list, tuple) or len(value) != 3 or type(value[0]) is not int
            or type(value[1]) is not int or type(value[2]) is not str):
        raise ValueError("Invalid scan")
    return tuple(value)


def normalize(seed, stage, output):
    """Validate the output shape without enforcing the downstream ordering assumptions."""
    cases = inputs(seed)[stage]
    if type(output) is not list or len(output) != len(cases):
        raise ValueError("Missing observations")
    if stage == 0:
        stream = [_row(x) for x in output[0]]
        if stream not in _interleavings(events(seed)):
            raise ValueError("Invalid merge")
        return [stream]
    if stage == 1:
        snapshots = [[_row(x) for x in result] for result in output]
        for (stream,), result in zip(cases, snapshots):
            if sorted(x[1] for x in result) != sorted({x[1] for x in stream}) or not all(x in stream for x in result):
                raise ValueError("Invalid snapshot")
        return snapshots
    choices = [_row(x) for x in output]
    if not all(x in rows for (rows,), x in zip(cases, choices)):
        raise ValueError("Invalid banner")
    return choices


def delivery_errors(parts, seed):
    export, compact, banner = parts
    streams, summaries = inputs(seed)[1:]
    rows = compact[streams.index((export[0],))]
    choice = banner[summaries.index((rows,))]
    expected = snapshot(events(seed))
    return [name for name, wrong in (("parcel_state", sorted(rows) != expected),
                                    ("latest_scan", choice != expected[-1])) if wrong]
