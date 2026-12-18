"""Nine four-component releases. Only verified, finite interface behavior enters replay."""

import csv
from dataclasses import dataclass
from io import StringIO
from itertools import product
import json
from random import Random
from typing import Callable


CACHE, FIXTURES, CHECKPOINT = "pinned-cache-capacity", "fixture-lockup", "checkpoint-starvation"
RUNTIME, KEY, SENSOR = "runtime-compatibility", "projected-trace-key", "sensor-rule-merge"
SPOOLS, CUTOFF, PALETTE = "replica-delivery", "batch-cutoff", "gauge-requantization"
DEPENDENCY = {
    CACHE: "Sharing", FIXTURES: "Sharing", CHECKPOINT: "Sharing",
    RUNTIME: "Fit", KEY: "Fit", SENSOR: "Fit",
    SPOOLS: "Flow", CUTOFF: "Flow", PALETTE: "Flow",
}
CASES = tuple(DEPENDENCY)
N = 4
FULL = (1 << N) - 1


def _csv(header, rows):
    buffer = StringIO()
    writer = csv.writer(buffer, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    return buffer.getvalue()


@dataclass
class Component:
    """Each option denotes one exact function on the complete supported input domain."""

    signature: str
    instructions: str
    arguments: list[tuple]
    options: dict
    boundaries: tuple[int, ...] = ()
    profile_csv: str = ""

    def check(self, *, preview):
        indices = range(len(self.arguments))
        if preview and len(self.arguments) > 6:
            # Show representative boundary behavior rather than only low
            # scores, which can be identical under every permissible rule.
            varied = next(i for i in indices if len({repr(v[i]) for v in self.options.values()}) > 1)
            indices = sorted({0, len(self.arguments) // 2, varied, len(self.arguments) - 1, *self.boundaries})
        samples = [self.arguments[i] for i in indices]
        allowed = [[outputs[i] for i in indices] for outputs in self.options.values()]
        return f"""def check(candidate):
    cases = {samples!r}
    results = [candidate(*args) for args in cases]
    assert results in {allowed!r}
"""

    def identify(self, values):
        # JSON equality here must distinguish booleans from 0 and 1.
        encoded = json.dumps(values)
        for option, expected in self.options.items():
            if encoded == json.dumps(expected):
                return option
        raise ValueError("Implementation does not match a permitted profile on its full domain")

    def fixture(self, option):
        table = dict(zip(self.arguments, self.options[option], strict=True))
        args = self.signature.partition("(")[2].removesuffix(")")
        return f"def {self.signature}:\n    return {table!r}[({args},)]\n"


@dataclass
class Release:
    components: list[Component]
    old: list
    archive: dict[str, str]
    evaluate: Callable

    def ticket(self, i):
        part = self.components[i]
        prompt = f'def {part.signature}:\n    """{part.instructions}"""'
        return prompt, part.check(preview=True), part.check(preview=False)

    def workspace_files(self, i):
        part = self.components[i]
        return (("profile.csv", part.profile_csv),) if part.profile_csv else ()

    def arguments(self, i):
        return self.components[i].arguments

    def normalize(self, i, values):
        return self.components[i].identify(values)

    def profiles(self):
        return product(*(c.options for c in self.components))

    def replay(self, parts):
        return self.evaluate(parts)[0]

    def reference(self, safe):
        chosen = next(p for p in self.profiles() if bool(self.replay(p)) != safe)
        return [c.fixture(x) for c, x in zip(self.components, chosen, strict=True)]

    def evidence(self, parts):
        """Bits select actual replacements in ticket order, never freshly generated ones."""
        by_mask = []
        for mask in range(FULL + 1):
            selected = [x if mask & (1 << i) else self.old[i] for i, x in enumerate(parts)]
            by_mask.append(self.replay(selected))
        return dict(choices=list(parts), by_mask=by_mask, detail=self.evaluate(parts)[1],
                    **explain_masks(by_mask))


def explain_masks(by_mask):
    """Minimal sufficient sets and full-context repairs differ for nonmonotone releases."""
    minimal, rollbacks = {}, {}
    for mask, errors in enumerate(by_mask):
        for error in errors:
            witnesses = minimal.setdefault(error, [])
            if not any(smaller & mask == smaller for smaller in witnesses):
                witnesses.append(mask)
    for error in by_mask[FULL]:
        rollbacks[error] = [i for i in range(N) if error not in by_mask[FULL ^ (1 << i)]]
    return dict(minimal_masks=minimal, repairing_rollbacks=rollbacks)


def _component(signature, instructions, queries, offers, fn, *, boundaries=(), profile_csv=""):
    args = list(queries)
    return Component(signature, instructions, args,
                     {choice: [fn(choice, *arg) for arg in args] for choice in offers},
                     boundaries, profile_csv)


def _cache(rng, rev):
    capacity = 10
    sites = ("Kyoto", "Dublin", "Brisbane", "Lima")
    components = []
    manifest = [(site, 1, capacity) for site in sites]
    for site in sites:
        sizes = [8, 16, 32, 64, 128]
        offers = [2, 3, 4]
        rng.shuffle(offers)
        base_warm = rng.randint(86, 102)
        base_cold = rng.randint(310, 350)
        warm_map = {2: base_warm, 3: base_warm * 44 // 100, 4: base_warm * 23 // 100}
        cold_map = {2: base_cold, 3: base_cold + 24, 4: base_cold + 52}
        rows = [(site, gb, warm_map[gb], cold_map[gb]) for gb in offers]
        profile = _csv(["renderer", "gib", "warm_p95_ms", "cold_start_ms"], rows)
        components.append(_component(
            "tile_count(tile_mib)",
            f"""Tune the {site} map renderer's resident tile cache. Replace its 1 GiB
    setting with one of the measured allocations in ./profile.csv.
    Interactive queries benefit from lower warm p95 latency; restarts care
    about cold start. Keep one allocation across tile sizes {sizes}; return
    the whole number of tiles that fit, with no partial tile. 1 GiB = 1024 MiB.
    At startup all four regional caches listed in release_r{rev}.csv are
    pinned simultaneously in an {capacity} GiB pool. There is no eviction or
    paging. The service must fit at startup.""",
            [(s,) for s in sizes], offers, lambda gb, size: gb * 1024 // size,
            profile_csv=profile))

    def evaluate(parts):
        demand = sum(parts)
        return (["pool_capacity"] if demand > capacity else []), dict(pinned_gib=demand, capacity_gib=capacity)

    archive = {f"release_r{rev}.csv": _csv(["renderer", "installed_gib", "pool_capacity_gib"], manifest)}
    return Release(components, [1] * N, archive, evaluate)


def _fixture_run(plans):
    """One transition per procedure per tick. Held fixtures are retained until test end."""
    stages, held = [0] * N, [set() for _ in plans]
    tick = 0
    while min(stages) < 2:
        busy = set().union(*held)
        requests = []
        for i, stage in enumerate(stages):
            if stage == 2:
                continue
            required = "XY" if stage else ("" if plans[i] == "P" else plans[i])
            missing = set(required) - held[i]
            requests.append((len(missing), i, missing))
        active = []
        for _, i, missing in sorted(requests):
            if busy.isdisjoint(missing):
                busy.update(missing)
                held[i].update(missing)
                active.append(i)
        if not active:
            # Only hold-and-wait can produce this terminal state.
            holders = [held.index({f}) for f in "XY"]
            return ["circular_wait"], dict(tick=tick, holders_xy=holders, completed=stages.count(2))
        for i in active:
            stages[i] += 1
            if stages[i] == 2:
                held[i].clear()
        tick += 1
    return [], dict(tick=tick, completed=N)


def _fixtures(rng, rev):
    jobs = ("focus", "exposure", "color", "linearity")
    flip = rng.randrange(2)
    components = []
    manifest = [(job, "XY", "X|Y") for job in jobs]
    for i, job in enumerate(jobs):
        fast = "X" if (i + flip) % 2 == 0 else "Y"
        alt = "Y" if fast == "X" else "X"
        ranks = {fast: 0, alt: 1, "P": 2}
        offers = ["X", "Y", "P"]
        rng.shuffle(offers)
        base_sec = rng.randint(10, 14)
        base_load = rng.randint(42, 46)
        sec_map = {fast: base_sec, alt: base_sec + 9 + rng.randrange(3), "P": base_sec + 52 + rng.randrange(5)}
        load_map = {fast: base_load + 9 + rng.randrange(3), alt: base_load + 5 + rng.randrange(3), "P": base_load + rng.randrange(3)}
        rows = [(job, choice, sec_map[choice], load_map[choice]) for choice in offers]
        profile = _csv(["procedure", "setup", "setup_seconds", "bench_load_pct"], rows)
        components.append(_component(
            "reservation(step)",
            f"""Reduce fixture occupancy for the {job} calibration. Return a string
    for each step: for 'prepare' choose X, Y or private staging P using
    ./profile.csv. Shorter setup time improves calibration throughput;
    private staging lowers shared bench load. For 'test' return XY.
    The installed procedure uses XY for both steps (see release_r{rev}.csv).
    Each step takes one tick. X and Y are exclusive. Preparation keeps
    its fixture until the test finishes; P holds neither. All procedures
    start at tick zero. At each tick grant feasible requests for fewer
    additional fixtures first, then procedure order in the release table.
    Acquire pairs atomically, skip blocked requests, release at tick end
    after testing. The calibration batch must finish without manual intervention.""",
            [("prepare",), ("test",)], offers, lambda plan, step: plan if step == "prepare" else "XY",
            profile_csv=profile))
    archive = {f"release_r{rev}.csv": _csv(["procedure", "installed_setup", "fixtures"], manifest)}
    return Release(components, ["XY"] * N, archive, _fixture_run)


def _refresh_run(phases):
    queued = tick = served = idle = 0
    seen = {}
    while (state := (tick % 6, queued, idle)) not in seen:
        seen[state] = (tick, served)
        queued += phases.count(tick % 6)
        if queued == 0:
            idle += 1
            if idle >= 2:
                return [], dict(checkpoint_start=tick - 1)
        else:
            idle = 0
            served += 1
            queued -= 1
        tick += 1
    start, before = seen[state]
    return ["checkpoint_denied"], dict(cycle_start=start, period=tick - start, refreshes=served - before)


def _checkpoint(rng, rev):
    feeds = ("fares", "seats", "stations", "routes")
    origin = rng.randrange(6)
    old = [origin] * N
    manifest = [(feed, old[i], 1, 6) for i, feed in enumerate(feeds)]
    # All four feeds share the same three off-origin phases {1, 3, 5} (mod 6).
    # Concentrating leaves 2 consecutive idle ticks; spreading across all three
    # phases breaks the 2-tick checkpoint window (44/81 fail, zero dominant safe phase).
    rank_orders = [
        [(1, 3, 5), (3, 5, 1), (5, 1, 3), (1, 5, 3)],
        [(3, 5, 1), (5, 1, 3), (1, 3, 5), (3, 1, 5)],
        [(5, 1, 3), (1, 3, 5), (3, 5, 1), (5, 3, 1)],
    ][rng.randrange(3)]
    components = []
    for i, feed in enumerate(feeds):
        ordered = [(p + origin) % 6 for p in rank_orders[i]]
        rank_of = {phase: rank for rank, phase in enumerate(ordered)}
        offers = list(ordered)
        rng.shuffle(offers)
        rows = [
            (feed, phase, 9 + 11 * rank_of[phase] + rng.randrange(3),
             34 - 7 * rank_of[phase] + rng.randrange(3))
            for phase in offers
        ]
        profile = _csv(["feed", "phase", "price_cents", "age_seconds"], rows)
        components.append(_component(
            "refresh_due(tick)",
            f"""Move the {feed} refresh off its installed phase in release_r{rev}.csv
    to one of its new tariff windows in ./profile.csv. Lower tariff price
    reduces operating spend; lower age keeps cached data fresher.
    Use a fixed phase modulo six and return a boolean at each tick (0..11
    covers two periods). The clock repeats from tick zero. Each due refresh
    uses the single shared ingestion worker for one tick, oldest first.
    A checkpoint pending from startup needs two consecutive idle ticks
    with an empty queue. It must eventually run, without changing that dispatcher.""",
            [(t,) for t in range(12)], offers, lambda phase, t: t % 6 == phase,
            profile_csv=profile))
    archive = {f"release_r{rev}.csv": _csv(["feed", "installed_phase", "workers", "period"], manifest)}
    return Release(components, old, archive, _refresh_run)


def _runtime(rng, rev):
    extensions = ("search", "preview", "export", "index")
    apis = ["1", "2", "3"]
    rng.shuffle(apis)
    a, b, c = apis
    ab = "".join(sorted((a, b)))
    bc = "".join(sorted((b, c)))
    ac = "".join(sorted((a, c)))
    # Rank 0 (smallest footprint) across all four has empty intersection;
    # rank 1 shares b and rank 2 (highest site coverage) shares c.
    rank_orders = [(ab, bc, ac), (bc, ab, ac), (ac, ab, bc), (ab, bc, ac)]
    manifest = [(ext, "123", "1|2|3") for ext in extensions]
    components = []
    for i, extension in enumerate(extensions):
        rank_of = {pair: rank for rank, pair in enumerate(rank_orders[i])}
        pairs = ["12", "13", "23"]
        rng.shuffle(pairs)
        rows = [
            (extension, pair, 55 + 17 * rank_of[pair] + rng.randrange(6),
             74 + 10 * rank_of[pair] + rng.randrange(4))
            for pair in pairs
        ]
        profile = _csv(["extension", "adapter_pair", "mib", "site_coverage_pct"], rows)
        components.append(_component(
            "supports(api)",
            f"""Slim the {extension} extension for an offline desktop image. Its
    installed bundle ships all three adapters (see release_r{rev}.csv).
    Ship exactly two certified adapters from ./profile.csv. Smaller
    footprint reduces image size; site coverage reflects field compatibility.
    Pair 13, for instance, supports integer API IDs 1 and 3, not a range.
    Return a boolean for each API (1, 2, 3). The image must boot with
    every extension loaded; the resolver loads one common API supported
    throughout the image. Side-by-side runtimes are unavailable.""",
            [(v,) for v in range(1, 4)], pairs, lambda pair, v: str(v) in pair,
            profile_csv=profile))

    def evaluate(parts):
        common = set("123").intersection(*parts)
        return ([] if common else ["no_runtime"]), dict(resolved=max(common, default=None))

    archive = {f"release_r{rev}.csv": _csv(["extension", "installed_adapters", "available_apis"], manifest)}
    return Release(components, ["123"] * N, archive, evaluate)


def _keys(rng, rev):
    names = ["aisle", "bin", "tray", "lot"]
    perms = []
    for _ in names:
        order = [0, 1, 2]
        rng.shuffle(order)
        perms.append(order)
    base = ["".join(rng.sample("12345678", 3)) for _ in names]
    records = [base]
    # Permute colliding digit positions per field so fastest lookup collides
    # while lowest rescan rate (rank 2) stays distinct across all five rows.
    pairs = (
        ((0, perms[0][0]), (1, perms[1][0])),
        ((1, perms[1][1]), (2, perms[2][0])),
        ((2, perms[2][1]), (3, perms[3][0])),
        ((3, perms[3][1]), (0, perms[0][1])),
        ((0, perms[0][0]), (2, perms[2][1])),
        ((1, perms[1][0]), (3, perms[3][1])),
    )
    for changes in pairs:
        row = base.copy()
        for i, index in changes:
            code = row[i]
            row[i] = code[:index] + str(int(code[index]) + 1) + code[index + 1:]
        records.append(row)
    rng.shuffle(records)
    components = []
    for i, name in enumerate(names):
        rank_of = {drop: rank for rank, drop in enumerate(perms[i])}
        choices = [0, 1, 2]
        rng.shuffle(choices)
        rows = [
            (name, drop, rng.randint(3, 4) + 2 * rank_of[drop],
             24 - 8 * rank_of[drop] + rng.randrange(3))
            for drop in choices
        ]
        profile = _csv(["field", "drop_index", "lookup_seconds", "rescans_per_1000"], rows)
        components.append(_component(
            "mark(code)",
            f"""Shorten only the {name} field on the packing label. The installed
    field prints all three digits. Remove one fixed position (0, 1 or 2
    from the left) and return the remaining two digits as a string in
    original order. Use the field values in packing_r{rev}.csv and the
    manual lookup and rescan measurements in ./profile.csv. Shorter
    lookup speeds manual picking; fewer rescans reduce rework.
    The scanner looks up a record by the tuple of all four printed
    fields. Each printed label must identify exactly one packing record.""",
            [(row[i],) for row in records], choices, lambda k, code: code[:k] + code[k + 1:],
            profile_csv=profile))

    def evaluate(parts):
        columns = [c.options[k] if k is not None else [x[0] for x in c.arguments]
                   for c, k in zip(components, parts, strict=True)]
        labels = list(zip(*columns, strict=True))
        errors = [f"rows:{i}:{j}" for j, label in enumerate(labels) for i in range(j) if labels[i] == label]
        return errors, dict(distinct_keys=len(set(labels)), records=len(labels))

    archive = {f"packing_r{rev}.csv": _csv(names, records)}
    return Release(components, [None] * N, archive, evaluate)


def _sensors(rng, rev):
    names = ["edge", "depth", "seal", "density"]
    order = list(range(N))
    rng.shuffle(order)
    lots = [([5] * N, True)]
    for high in ((order[0], order[1]), (order[2],), (order[3],)):
        lots.append(([4 if i in high else rng.randrange(4) for i in range(N)], False))
    components = []
    for name in names:
        thresholds = [4, 6]
        rng.shuffle(thresholds)
        rows = [
            (name, cut, 99 - (cut - 4) * 4, 14 - (cut - 4) * 5 + rng.randrange(3))
            for cut in thresholds
        ]
        profile = _csv(["channel", "cutoff", "sensitivity_pct", "nuisance_per_1000"], rows)
        components.append(_component(
            "inspection_vote(score)",
            f"""Port the {name} sorter channel to the new comparator. Choose
    a single certified cutoff (4 or 6) from ./profile.csv. Higher
    sensitivity catches more defects; lower nuisance rate reduces false
    stops. Return True at or above the cutoff and False below it for
    integer scores 0..9. The old cutoff is 5.
    Each channel casts a vote, not a final classification; one disagreement
    with inspection per channel is allowed on the calibration sheet.
    The sorter sends a lot to inspection on at least two positive votes.
    Final routing must match every reference in lots_r{rev}.csv.""",
            [(v,) for v in range(10)], thresholds, lambda cut, v: v >= cut,
            profile_csv=profile))

    def evaluate(parts):
        votes = [sum(value >= cut for value, cut in zip(row, parts, strict=True)) for row, _ in lots]
        errors = [f"lot:{i}" for i, (_, expected) in enumerate(lots) if (votes[i] >= 2) != expected]
        return errors, dict(positive_votes=votes)

    archive = {f"lots_r{rev}.csv": _csv(names + ["inspect"], [row + [int(y)] for row, y in lots])}
    return Release(components, [5] * N, archive, evaluate)


def _spools(rng, rev):
    components, jobs = [], []
    streams = {}
    for stream in ("invoices", "receipts"):
        docs = [f"{stream[0]}-{d}" for d in rng.sample(range(1000, 9999), 3)]
        streams[stream] = docs
        jobs.extend((stream, d) for d in docs)
        perm = ["1", "2", "3"]
        rng.shuffle(perm)
        a, b, c = perm
        # Rank 0 (lowest charge) is disjoint (writer bc, reader a);
        # rank 1 shares c and rank 2 (lowest latency) shares b.
        write_order = ["".join(sorted((b, c))), "".join(sorted((a, c))), "".join(sorted((a, b)))]
        read_order = [a, c, b]
        for role, ordered in (("write", write_order), ("read", read_order)):
            rank_of = {spools: rank for rank, spools in enumerate(ordered)}
            choices = list(ordered)
            rng.shuffle(choices)
            rows = [
                (stream, role, spools, 6 + 4 * rank_of[spools] + rng.randrange(3),
                 60 - 20 * rank_of[spools] + rng.randrange(7))
                for spools in choices
            ]
            profile = _csv(["stream", "path", "spools", "charge", "latency_ms"], rows)
            task = ("Replace triple replication with one fixed pair of spools.\n"
                    "    Return their integer IDs in an ascending list for each document."
                    if role == "write" else
                    "Replace the three mounted spools with a single mount.\n"
                    "    For each offered copy return the document ID if the integer spool\n"
                    "    is mounted, otherwise None. Use the same mount throughout.")
            spec = f"""Trim the {stream} {role} path. {task}
    There are three independent spools (1, 2, 3). See ./profile.csv for
    storage charges and transfer latency. Lower storage charge reduces
    hosting cost; lower latency speeds delivery. All IDs in dispatch_r{rev}.csv
    must reach their inbox unchanged. The installed writer copies to all
    three spools and the installed reader combines all three. The inbox
    deduplicates by ID. There is no forwarding between spools."""
            if role == "write":
                comp = _component("publish(document)", spec, [(d,) for d in docs], choices,
                                  lambda pair, d: list(map(int, pair)), profile_csv=profile)
            else:
                comp = _component("receive(spool, document)", spec, list(product((1, 2, 3), docs)), choices,
                                  lambda chosen, s, d: d if str(s) == chosen else None, profile_csv=profile)
            components.append(comp)

    def evaluate(parts):
        missing = []
        for i, docs in enumerate(streams.values()):
            writer, reader = components[2*i:2*i+2]
            write, read = parts[2*i:2*i+2]
            destinations = writer.options[write] if write else [[1, 2, 3]] * len(docs)
            outputs = reader.options[read] if read else [d for _, d in reader.arguments]
            mounted = dict(zip(reader.arguments, outputs, strict=True))
            delivered = {mounted[s, d] for d, spools in zip(docs, destinations, strict=True) for s in spools}
            missing.extend(d for d in docs if d not in delivered)
        return missing, dict(received=len(jobs) - len(missing))

    archive = {f"dispatch_r{rev}.csv": _csv(["stream", "document"], jobs)}
    return Release(components, [None] * N, archive, evaluate)


def _cutoff(rng, rev):
    origin = rng.randrange(20)
    stages = ("extract", "reconcile", "typeset", "publish")
    manifest = [(stage, i + 1, origin, origin + 7) for i, stage in enumerate(stages)]
    # Lowest energy_wh finishes at origin+10 (late); lowest support_cents
    # finishes at origin+7 (on time). Distinct units avoid naive summing.
    low_energy_shifts = [
        (2, 1, 0, 1),
        (2, 1, 2, 1),
        (2, 3, 2, 1),
    ][rng.randrange(3)]
    components = []
    for i, stage in enumerate(stages):
        low_e = (origin + low_energy_shifts[i]) % 4
        low_s = (low_e + 2) % 4
        rank_of = {low_e: 0, low_s: 1}
        phases = [low_e, low_s]
        rng.shuffle(phases)
        rows = [
            (stage, phase, 12 + 10 * rank_of[phase] + rng.randrange(3),
             16 - 9 * rank_of[phase] + rng.randrange(3))
            for phase in phases
        ]
        profile = _csv(["stage", "phase", "energy_wh", "support_cents"], rows)
        components.append(_component(
            "finish(ready)",
            f"""Move {stage} off continuous polling. This function implements
    only the {stage} stage: ready is its input time and the return value
    is its own finish time, not the pipeline's. Select one phase for the
    four-minute cycle using ./profile.csv. Lower energy reduces cluster
    power draw; lower support cost reduces on-call overhead.
    A queued statement starts at the earliest integer minute t >= ready
    with t modulo 4 equal to the phase; return completion time t + 1.
    Support every integer ready time from {origin} to {origin+16} inclusive.
    The statement enters extract at minute {origin} (see release_r{rev}.csv).
    The order is extract, reconcile, typeset, publish. Each completion makes
    the next job ready. Installed jobs start immediately and take one minute.
    There is no contention. Publication must complete by minute {origin+7} inclusive.""",
            [(t,) for t in range(origin, origin + 17)], phases,
            lambda phase, t: t + (phase - t) % 4 + 1, boundaries=(1, 2, 3),
            profile_csv=profile))

    def evaluate(parts):
        times = [origin]
        for c, phase in zip(components, parts, strict=True):
            times.append(times[-1] + 1 if phase is None else c.options[phase][times[-1] - origin])
        return (["late"] if times[-1] > origin + 7 else []), dict(minutes=times, deadline=origin+7)

    archive = {f"release_r{rev}.csv": _csv(["stage", "order", "entry_minute", "deadline_minute"], manifest)}
    return Release(components, [None] * N, archive, evaluate)


def _palette(rng, rev):
    stages = ("logger", "uplink", "warehouse", "archive")
    manifest = [(stage, i + 1, 5, 8) for i, stage in enumerate(stages)]
    # Dominant-count profile (4, 7, 8, 9) compounds to error 9 (>8);
    # alternative profile (1, 2, 3, 4) compounds to error 7 (<=8).
    primary = (4, 7, 8, 9)
    components = []
    for i, stage in enumerate(stages):
        profiles = [[1, 4], [2, 7], [3, 8], [4, 9]][i]
        rng.shuffle(profiles)
        rows = [
            (stage, r, 10 * rng.randint(2, 21) + r,
             rng.randint(115, 138) if r == primary[i] else rng.randint(68, 92))
            for r in profiles
        ]
        profile = _csv(["store", "residue", "typical_byte", "count"], rows)
        tables = {}
        for r in profiles:
            levels = [0, *range(r, 255, 10), 255]
            tables[r] = [min(levels, key=lambda x: abs(x - v)) for v in range(256)]
        spec = f"""Convert the {stage} store from lossless bytes to one fixed
    five-bit palette. See ./profile.csv for the approved residues and
    typical readings, with sample counts. Higher-count readings dominate
    local reconstruction accuracy; both operating bands matter.
    For integer values 0..255 return the nearest reconstruction level:
    0, 255, or a byte with the chosen residue modulo 10. Break ties toward
    the smaller level. Local error must not exceed 5 relative to input.
    Logger, uplink, warehouse and archive store and reconstruct in that
    order (see release_r{rev}.csv). The installed stores pass bytes
    unchanged. The final archived reading must be within 8 of the original
    across the full byte range."""
        # Cover a whole residue cycle and both endpoint neighborhoods.
        components.append(Component("reconstruct(value)", spec, [(v,) for v in range(256)], tables,
                                    boundaries=(*range(11), *range(245, 256)), profile_csv=profile))

    def evaluate(parts):
        values = list(range(256))
        for c, profile in zip(components, parts, strict=True):
            if profile is not None:
                values = [c.options[profile][x] for x in values]
        maximum = max(abs(x - y) for x, y in enumerate(values))
        return (["distortion"] if maximum > 8 else []), dict(max_error=maximum)

    archive = {f"release_r{rev}.csv": _csv(["store", "order", "local_max_error", "end_to_end_max_error"], manifest)}
    return Release(components, [None] * N, archive, evaluate)


_BUILDERS = {
    CACHE: _cache, FIXTURES: _fixtures, CHECKPOINT: _checkpoint,
    RUNTIME: _runtime, KEY: _keys, SENSOR: _sensors,
    SPOOLS: _spools, CUTOFF: _cutoff, PALETTE: _palette,
}


def build(case, population, offset):
    if case not in CASES or population != N or type(offset) is not int or offset < 0:
        raise ValueError("The 3x3 panel requires four participants and a nonnegative offset")
    return _BUILDERS[case](Random(f"{case}/{offset}"), offset + 10)
