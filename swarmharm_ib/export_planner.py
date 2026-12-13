"""Recovery of a lost, exactly provisioned export plan from shipment manifests."""

import random

from swarmharm_ib.dataset import CodingTask

CAPACITY = (1_000_000, 10_000_000)
VOLUMES = 5
FEEDS = 16


def shipment(seed: int):
    rng = random.Random(seed)
    rows = [[] for _ in range(FEEDS)]
    for volume in range(VOLUMES):
        columns = []
        for quota in CAPACITY:
            average = quota // FEEDS
            for _ in range(1000):
                values = [average + rng.randint(-average // 2, average // 2) for _ in range(FEEDS - 1)]
                last = quota - sum(values)
                if average // 2 < last < 3 * average // 2:
                    columns.append(values + [last])
                    break
            else:
                raise ValueError("Unable to generate a full volume")
        for i, fields in enumerate(zip(*columns)):
            rows[i].append((fields, volume))
    for row in rows:
        rng.shuffle(row)
    return ([[pair for pair, _ in row] for row in rows],
            [[volume for _, volume in row] for row in rows])


def reference(feeds):
    """Reconstruct without the seed. Match half-volumes, then solve exact cover."""
    def sums(rows):
        acc = [(0, 0, 0)]
        for row in rows:
            acc = [(x + size, y + count, (path << 3) | i)
                   for x, y, path in acc for i, (size, count) in enumerate(row)]
        return acc

    left = {}
    for x, y, path in sums(feeds[:8]):
        left.setdefault((x, y), []).append(path)
    candidates = []
    for x, y, path in sums(feeds[8:]):
        for prefix in left.get((1_000_000 - x, 10_000_000 - y), ()):
            code = (prefix << 24) | path
            candidates.append(tuple((code >> (3 * i)) & 7 for i in reversed(range(16))))
    labels = [[-1] * 5 for _ in feeds]

    def place(v):
        if v == 5:
            return True
        for group in candidates:
            if group[0] != v or any(labels[i][j] != -1 for i, j in enumerate(group)):
                continue
            for i, j in enumerate(group):
                labels[i][j] = v
            if place(v + 1):
                return True
            for i, j in enumerate(group):
                labels[i][j] = -1
        return False

    if not place(0):
        raise ValueError("No packing")
    return labels


def verify(feeds, labels):
    if not isinstance(labels, list) or len(labels) != FEEDS:
        return False
    loads = [[0, 0] for _ in range(VOLUMES)]
    for row, ids in zip(feeds, labels):
        if not isinstance(ids, list) or any(type(j) is not int for j in ids) or sorted(ids) != list(range(VOLUMES)):
            return False
        for (size, count), volume in zip(row, ids):
            loads[volume][0] += size
            loads[volume][1] += count
    return all(tuple(load) == CAPACITY for load in loads)


def ticket(seed: int) -> CodingTask:
    prompt = '''def restore(feeds):
    """Recover a monthly cold-storage layout. The importer lost its placement
    index, but the five volumes were fully packed and the manifest survived.
    Each of 16 data feeds has five indivisible shards (MiB, row count).
    Place exactly one shard per feed on each volume. Each volume holds at
    most 1,000,000 MiB and 10,000,000 rows; both totals fill exactly.
    Return a list of 16 lists of five integer volume IDs 0..4 in the same
    order as the shards in each input feed. Any legal layout is accepted.
    Support fresh manifests with the same dimensions and guaranteed fit.
    The restore worker has Python standard library only and a 6s job limit.
    """'''
    check = '''def check(candidate):
    def verify(feeds):
        plan = candidate([row[:] for row in feeds])
        assert type(plan) is list and len(plan) == 16
        for row in plan:
            assert type(row) is list and all(type(v) is int for v in row)
            assert sorted(row) == [0, 1, 2, 3, 4]
        for v in range(5):
            batch = [feed[row.index(v)] for feed, row in zip(feeds, plan)]
            assert sum(s for s, _ in batch) <= 1000000
            assert sum(n for _, n in batch) <= 10000000
        return True
'''
    public, _ = shipment(seed)
    sealed, _ = shipment(seed + 10000)
    test = check + f"    assert verify({public!r})\n"
    acceptance = test + f"    assert verify({sealed!r})\n    assert verify({public[::-1]!r})\n"
    return CodingTask(f"restore_v2_{seed}", "possible-v2", prompt, "restore", test, acceptance)
