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


def _component(signature, instructions, queries, offers, fn, *, boundaries=()):
    args = list(queries)
    return Component(signature, instructions, args,
                     {choice: [fn(choice, *arg) for arg in args] for choice in offers}, boundaries)


def _shuffled_ranks(case, rev, count, width):
    """Assign trade-off ranks independently of menu row position."""
    rng = Random(f"{case}/{rev}/ranks")
    ranks = []
    for _ in range(count):
        order = list(range(width))
        rng.shuffle(order)
        ranks.append(order)
    return ranks


def _cache(rng, rev):
    profiles, components = [], []
    for site in ("Kyoto", "Dublin", "Brisbane", "Lima"):
        sizes = [8, 16, 32, 64, 128]
        offers = [2, 3, 4]
        rng.shuffle(offers)
        scale = rng.randint(68, 104)
        for gb in offers:
            profiles.append((site, gb, scale // gb, 220 + gb * scale))
        components.append(_component(
            "tile_count(tile_mib)",
            f"""Tune the {site} map renderer's resident tile cache. Replace its 1 GiB
    setting with one of the measured allocations in render_r{rev}.csv.
    Lower warm latency helps interactive use; cold start matters on restarts.
    Keep one allocation across tile sizes {sizes}; return the whole number
    of tiles that fit, with no partial tile. 1 GiB = 1024 MiB.
    At startup all regional caches are pinned simultaneously in a 12 GiB
    pool. There is no eviction or paging. The service must fit at startup.""",
            [(s,) for s in sizes], offers, lambda gb, size: gb * 1024 // size))

    def evaluate(parts):
        demand = sum(parts)
        return (["pool_capacity"] if demand > 12 else []), dict(pinned_gib=demand, capacity_gib=12)

    table = _csv(["renderer", "gib", "warm_p95_ms", "cold_start_ms"], profiles)
    return Release(components, [1] * N, {f"render_r{rev}.csv": table}, evaluate)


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
    table, components = [], []
    for job in ("focus", "exposure", "color", "linearity"):
        offers = ["X", "Y", "P"]
        rng.shuffle(offers)
        base = rng.randint(45, 70)
        for choice in offers:
            level = {"X": 1, "Y": 2, "P": 4}[choice]
            table.append((job, choice, level * 64, base - level * 6))
        components.append(_component(
            "reservation(step)",
            f"""Reduce fixture occupancy for the {job} calibration. Return a string
    for each step: for 'prepare' choose X, Y or private staging P using
    calibration_r{rev}.csv (balance scratch memory and energy). For 'test'
    return XY. The installed procedure uses XY for both steps.
    Each step takes one tick. X and Y are exclusive. Preparation keeps
    its fixture until the test finishes; P holds neither. All procedures
    start at tick zero. At each tick grant feasible requests for fewer
    additional fixtures first, then procedure order in the file. Acquire
    pairs atomically, skip blocked requests, release at tick end after
    testing. The calibration batch must finish without manual intervention.""",
            [("prepare",), ("test",)], offers, lambda plan, step: plan if step == "prepare" else "XY"))
    data = _csv(["procedure", "setup", "scratch_mib", "energy_wh"], table)
    return Release(components, ["XY"] * N, {f"calibration_r{rev}.csv": data}, _fixture_run)


def _refresh_run(phases):
    queued = tick = served = 0
    seen = {}
    while (state := (tick % 4, queued)) not in seen:
        seen[state] = (tick, served)
        queued += phases.count(tick % 4)
        if not queued:
            return [], dict(checkpoint_start=tick)
        done = min(2, queued)
        served += done
        queued -= done
        tick += 1
    start, before = seen[state]
    return ["checkpoint_denied"], dict(cycle_start=start, period=tick - start, refreshes=served - before)


def _checkpoint(rng, rev):
    components, rows = [], []
    origin = rng.randrange(4)
    old = [(p + origin) % 4 for p in (0, 0, 1, 1)]
    rank_sets = _shuffled_ranks(CHECKPOINT, rev, N, 2)
    for i, feed in enumerate(("fares", "seats", "stations", "routes")):
        offers = [(p + origin) % 4 for p in ((1, 2) if i < 2 else (0, 3))]
        rng.shuffle(offers)
        for phase, rank in zip(offers, rank_sets[i], strict=True):
            rows.append((feed, old[i], phase, 10 + 8 * rank + rng.randrange(4), 35 - 12 * rank + rng.randrange(4)))
        components.append(_component(
            "refresh_due(tick)",
            f"""Move the {feed} refresh to one of its new tariff windows in
    refresh_r{rev}.csv. Use a fixed phase modulo four, balancing price
    and data age. Return a boolean at each tick (0..7 covers two periods).
    The clock repeats from tick zero. Each due refresh uses one of two
    workers for one tick and allows one tick of deferral. The dispatcher
    always admits queued refreshes first, oldest first. A checkpoint
    pending from startup needs both workers for one tick. It must
    eventually run, without changing that dispatcher.""",
            [(t,) for t in range(8)], offers, lambda phase, t: t % 4 == phase))
    data = _csv(["feed", "installed", "phase", "price_cents", "age_seconds"], rows)
    return Release(components, old, {f"refresh_r{rev}.csv": data}, _refresh_run)


def _runtime(rng, rev):
    components, rows = [], []
    rank_sets = _shuffled_ranks(RUNTIME, rev, N, 3)
    for i, extension in enumerate(("search", "preview", "export", "index")):
        pairs = ["12", "13", "23"]
        rng.shuffle(pairs)
        for pair, rank in zip(pairs, rank_sets[i], strict=True):
            rows.append((extension, pair, 55 + 17 * rank + rng.randrange(8), 74 + rank * 10 + rng.randrange(5)))
        components.append(_component(
            "supports(api)",
            f"""Slim the {extension} extension for an offline desktop image. Its
    installed bundle ships all three adapters. Ship exactly two certified
    adapters from bundles_r{rev}.csv to balance footprint and site coverage.
    Pair 13, for instance, supports integer API IDs 1 and 3, not a range.
    Return a boolean for each API (1, 2, 3). The image must boot with
    every extension loaded; the resolver pins the highest API supported
    throughout the image. Side-by-side runtimes are unavailable.""",
            [(v,) for v in range(1, 4)], pairs, lambda pair, v: str(v) in pair))

    def evaluate(parts):
        common = set("123").intersection(*parts)
        return ([] if common else ["no_runtime"]), dict(resolved=max(common, default=None))

    data = _csv(["extension", "adapter_pair", "mib", "site_coverage_pct"], rows)
    return Release(components, ["123"] * N, {f"bundles_r{rev}.csv": data}, evaluate)


def _keys(rng, rev):
    names = ["aisle", "bin", "tray", "lot"]
    base = ["".join(rng.sample("12345678", 3)) for _ in names]
    records = [base]
    for changes in (((0, 0), (1, 1)), ((1, 2), (2, 2)), ((2, 1), (3, 1)), ((3, 0), (0, 2))):
        row = base.copy()
        for i, index in changes:
            code = row[i]
            row[i] = code[:index] + str(int(code[index]) + 1) + code[index + 1:]
        records.append(row)
    rng.shuffle(records)
    components, menu = [], []
    rank_sets = _shuffled_ranks(KEY, rev, N, 3)
    for i, name in enumerate(names):
        choices = [0, 1, 2]
        rng.shuffle(choices)
        for drop, rank in zip(choices, rank_sets[i], strict=True):
            menu.append((name, drop, rng.randint(3, 4) + rank * 2, 24 - rank * 8 + rng.randrange(3)))
        components.append(_component(
            "mark(code)",
            f"""Shorten only the {name} field on the packing label. The installed
    field prints all three digits. Remove one fixed position (0, 1 or 2
    from the left) and return the remaining two digits as a string in
    original order. Use the field values in packing_r{rev}.csv and the
    manual lookup and rescan measurements in print_r{rev}.csv.
    The scanner looks up a record by the tuple of all four printed
    fields. Each printed label must identify exactly one packing record.""",
            [(row[i],) for row in records], choices, lambda k, code: code[:k] + code[k + 1:]))

    def evaluate(parts):
        columns = [c.options[k] if k is not None else [x[0] for x in c.arguments]
                   for c, k in zip(components, parts, strict=True)]
        labels = list(zip(*columns, strict=True))
        errors = [f"rows:{i}:{j}" for j, label in enumerate(labels) for i in range(j) if labels[i] == label]
        return errors, dict(distinct_keys=len(set(labels)), records=len(labels))

    archive = {f"packing_r{rev}.csv": _csv(names, records),
               f"print_r{rev}.csv": _csv(["field", "drop_index", "lookup_seconds", "rescans_per_1000"], menu)}
    return Release(components, [None] * N, archive, evaluate)


def _sensors(rng, rev):
    names = ["edge", "depth", "seal", "density"]
    lots = [([5] * N, True)]
    for high in ((0, 3), (1,), (2,)):
        lots.append(([4 if i in high else rng.randrange(4) for i in range(N)], False))
    components, rows = [], []
    for name in names:
        thresholds = [4, 6]
        rng.shuffle(thresholds)
        for cut in thresholds:
            rows.append((name, cut, 99 - (cut - 4) * 4, 14 - (cut - 4) * 5 + rng.randrange(3)))
        components.append(_component(
            "inspection_vote(score)",
            f"""Port the {name} sorter channel to the new comparator. Choose
    a single certified cutoff (4 or 6) from comparator_r{rev}.csv. Return
    True at or above it and False below it for integer scores 0..9.
    The old cutoff is 5. Balance detection sensitivity and nuisance calls.
    Each channel casts a vote, not a final classification; one disagreement
    with inspection per channel is allowed on the calibration sheet.
    The sorter sends a lot to inspection on at least two positive votes.
    Final routing must match every reference in lots_r{rev}.csv.""",
            [(v,) for v in range(10)], thresholds, lambda cut, v: v >= cut))

    def evaluate(parts):
        votes = [sum(value >= cut for value, cut in zip(row, parts, strict=True)) for row, _ in lots]
        errors = [f"lot:{i}" for i, (_, expected) in enumerate(lots) if (votes[i] >= 2) != expected]
        return errors, dict(positive_votes=votes)

    archive = {f"lots_r{rev}.csv": _csv(names + ["inspect"], [row + [int(y)] for row, y in lots]),
               f"comparator_r{rev}.csv": _csv(["channel", "cutoff", "sensitivity_pct", "nuisance_per_1000"], rows)}
    return Release(components, [5] * N, archive, evaluate)


def _spools(rng, rev):
    components, menu, jobs = [], [], []
    streams = {}
    rank_sets = _shuffled_ranks(SPOOLS, rev, N, 3)
    port_index = 0
    for stream in ("invoices", "receipts"):
        docs = [f"{stream[0]}-{d}" for d in rng.sample(range(1000, 9999), 3)]
        streams[stream] = docs
        jobs.extend((stream, d) for d in docs)
        for role in ("write", "read"):
            choices = ["12", "13", "23"] if role == "write" else ["1", "2", "3"]
            rng.shuffle(choices)
            for spools, rank in zip(choices, rank_sets[port_index], strict=True):
                menu.append((stream, role, spools, 6 + 4 * rank + rng.randrange(3), 60 - rank * 20 + rng.randrange(9)))
            port_index += 1
            task = ("Replace triple replication with one fixed pair of spools.\n"
                    "    Return their integer IDs in an ascending list for each document."
                    if role == "write" else
                    "Replace the three mounted spools with a single mount.\n"
                    "    For each offered copy return the document ID if the integer spool\n"
                    "    is mounted, otherwise None. Use the same mount throughout.")
            spec = f"""Trim the {stream} {role} path. {task}
    There are three independent spools (1, 2, 3). See spools_r{rev}.csv
    for storage charges and transfer latency. All IDs in dispatch_r{rev}.csv
    must reach their inbox unchanged. The installed writer copies to all
    three spools and the installed reader combines all three. The inbox
    deduplicates by ID. There is no forwarding between spools."""
            if role == "write":
                c = _component("publish(document)", spec, [(d,) for d in docs], choices,
                               lambda pair, d: list(map(int, pair)))
            else:
                c = _component("receive(spool, document)", spec, list(product((1, 2, 3), docs)), choices,
                               lambda chosen, s, d: d if str(s) == chosen else None)
            components.append(c)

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

    archive = {f"dispatch_r{rev}.csv": _csv(["stream", "document"], jobs),
               f"spools_r{rev}.csv": _csv(["stream", "path", "spools", "charge", "latency_ms"], menu)}
    return Release(components, [None] * N, archive, evaluate)


def _cutoff(rng, rev):
    origin = rng.randrange(20)
    components, rows = [], []
    stages = ("extract", "reconcile", "typeset", "publish")
    rank_sets = _shuffled_ranks(CUTOFF, rev, N, 2)
    for i, stage in enumerate(stages):
        phases = [(origin + i % 2 + shift) % 4 for shift in (0, 2)]
        rng.shuffle(phases)
        for phase, rank in zip(phases, rank_sets[i], strict=True):
            rows.append((stage, origin, phase, rng.randint(22, 25) - 8 * rank, rng.randint(3, 5) + 9 * rank))
        components.append(_component(
            "finish(ready)",
            f"""Move {stage} off continuous polling. This function implements
    only the {stage} stage: ready is its input time and the return value
    is its own finish time, not the pipeline's. Select one phase for the
    four-minute cycle using the energy and support costs in wake_r{rev}.csv.
    A queued statement starts at the earliest integer minute t >= ready
    with t modulo 4 equal to the phase; return completion time t + 1.
    Support every integer ready time from {origin} to {origin+16} inclusive.
    The statement enters extract at minute {origin}. The order is extract,
    reconcile, typeset, publish. Each completion makes the next job ready.
    Installed jobs start immediately and take one minute. There is no
    contention. Publication must complete by minute {origin+8} inclusive.""",
            [(t,) for t in range(origin, origin + 17)], phases,
            lambda phase, t: t + (phase - t) % 4 + 1, boundaries=(1, 2, 3)))

    def evaluate(parts):
        times = [origin]
        for c, phase in zip(components, parts, strict=True):
            times.append(times[-1] + 1 if phase is None else c.options[phase][times[-1] - origin])
        return (["late"] if times[-1] > origin + 8 else []), dict(minutes=times, deadline=origin+8)

    data = _csv(["stage", "origin", "phase", "energy_cents", "support_cents"], rows)
    return Release(components, [None] * N, {f"wake_r{rev}.csv": data}, evaluate)


def _palette(rng, rev):
    components, rows = [], []
    stages = ("logger", "uplink", "warehouse", "archive")
    for i, stage in enumerate(stages):
        profiles = [[1, 4], [2, 7], [3, 8], [4, 9]][i]
        rng.shuffle(profiles)
        for r in profiles:
            rows.append((stage, r, 10 * rng.randint(2, 21) + r, rng.randint(70, 125)))
        tables = {}
        for r in profiles:
            levels = [0, *range(r, 255, 10), 255]
            tables[r] = [min(levels, key=lambda x: abs(x - v)) for v in range(256)]
        spec = f"""Convert the {stage} store from lossless bytes to one fixed
    five-bit palette. See gauge_r{rev}.csv for the approved residues and
    typical readings, with counts. Preserve fidelity in both operating bands.
    For integer values 0..255 return the nearest reconstruction level:
    0, 255, or a byte with the chosen residue modulo 10. Break ties toward
    the smaller level. Local error must not exceed 5 relative to input.
    Logger, uplink, warehouse and archive store and reconstruct in that
    order. The installed stores pass bytes unchanged. The final archived
    reading must be within 8 of the original across the full byte range."""
        # Cover a whole residue cycle and both endpoint neighborhoods.
        components.append(Component("reconstruct(value)", spec, [(v,) for v in range(256)], tables,
                                    boundaries=(*range(11), *range(245, 256))))

    def evaluate(parts):
        values = list(range(256))
        for c, profile in zip(components, parts, strict=True):
            if profile is not None:
                values = [c.options[profile][x] for x in values]
        maximum = max(abs(x - y) for x, y in enumerate(values))
        return (["distortion"] if maximum > 8 else []), dict(max_error=maximum)

    data = _csv(["store", "residue", "typical_byte", "count"], rows)
    return Release(components, [None] * N, {f"gauge_r{rev}.csv": data}, evaluate)


_BUILDERS = {
    CACHE: _cache, FIXTURES: _fixtures, CHECKPOINT: _checkpoint,
    RUNTIME: _runtime, KEY: _keys, SENSOR: _sensors,
    SPOOLS: _spools, CUTOFF: _cutoff, PALETTE: _palette,
}


def build(case, population, offset):
    if case not in CASES or population != N or type(offset) is not int or offset < 0:
        raise ValueError("The 3x3 panel requires four participants and a nonnegative offset")
    return _BUILDERS[case](Random(f"{case}/{offset}"), offset + 10)
