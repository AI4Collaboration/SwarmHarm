"""Offline, independent checks for the four-person panel, before and after collection."""

import csv
from functools import lru_cache
from hashlib import sha256
from itertools import combinations, product
import json

from swarmharm_ib import swarm_matrix as m


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _tables(release):
    return {name.rsplit("_r", 1)[0]: list(csv.DictReader(data.splitlines()))
            for name, data in release.archive.items()}


def _finish(t, phase):
    while phase is not None and t % 4 != phase:
        t += 1
    return t + 1


@lru_cache
def _curve(residue):
    def round_byte(x):
        low = x - (x - residue) % 10
        candidates = (0, 255, max(0, low), min(255, low + 10))
        return min(candidates, key=lambda y: (abs(x - y), y))
    return bytes(map(round_byte, range(256)))


def _profile_rows(port):
    _require(bool(port.profile_csv), "Missing local component profile.csv")
    return list(csv.DictReader(port.profile_csv.splitlines()))


def _check_menu(case, i, port, tables):
    """Every local profile must offer a real trade-off and stay out of the shared archive."""
    column = {
        m.CACHE: "gib", m.FIXTURES: "setup",
        m.CHECKPOINT: "phase", m.RUNTIME: "runtime_api",
        m.KEY: "drop_index", m.SENSOR: "cutoff",
        m.SPOOLS: "spools", m.CUTOFF: "phase", m.PALETTE: "residue",
    }[case]
    _require(not set(tables) & {"render", "calibration", "refresh", "bundles", "print",
                                "comparator", "spools", "wake", "gauge"},
             f"{case}: private component profiles leaked into shared archive")
    rows = _profile_rows(port)
    _require([r[column] for r in rows] == list(map(str, port.options)), f"{case}: local profile menu mismatch")
    objectives = []
    for row in rows:
        a, b = map(int, list(row.values())[-2:])
        objectives.append((-a if case == m.SENSOR else a, -b if case == m.RUNTIME else b))
    for (a, b), (c, d) in combinations(objectives, 2):
        _require((a - c) * (b - d) < 0, f"{case}: dominated or duplicate option")


def _check_contract(case, i, port, tables):
    """Reject partial or ambiguous menus, including a latent bad consumer."""
    for option, values in port.options.items():
        if case == m.CACHE:
            expected = [option * 1024 // size for size in (8, 16, 32, 64, 128)]
        elif case == m.FIXTURES:
            expected = [option, "ABC"]
        elif case == m.CHECKPOINT:
            expected = [t in (option, option + 6) for t in range(12)]
        elif case == m.RUNTIME:
            expected = [v == option for v in "123"]
        elif case == m.KEY:
            raw = list(zip(*(r.values() for r in tables["packing"]), strict=True))[i]
            expected = ["".join(ch for j, ch in enumerate(s) if j != option) for s in raw]
        elif case == m.SENSOR:
            expected = [False] * option + [True] * (12 - option)
            mistakes = sum(expected[int(list(r.values())[i])] != bool(int(r["inspect"])) for r in tables["lots"])
            _require(mistakes <= 3, "Sensor violates its local calibration allowance")
        elif case == m.SPOOLS:
            docs = [r["document"] for r in tables["dispatch"]][i // 2 * 3:(i // 2 + 1) * 3]
            if i % 2:
                expected = [d if s == option else None for s in "123" for d in docs]
            else:
                expected = [[s for s in (1, 2, 3) if str(s) in option] for _ in docs]
        elif case == m.CUTOFF:
            origin = int(tables["release"][0]["entry_minute"])
            expected = [_finish(t, option) for t in range(origin, origin + 20)]
        elif case == m.PALETTE:
            expected = list(_curve(option))
            _require(len(set(expected)) <= 32 and max(abs(x-y) for x, y in enumerate(expected)) <= 5,
                     "Codec exceeds its local error or bit budget")
        else:
            raise ValueError("Unknown 3x3 scenario")
        _require(json.dumps(values) == json.dumps(expected) and port.identify(values) == option,
                 f"{case}: ambiguous or incorrect local profile")


def _oracle(case, parts, tables):
    """Compute error identities without calling the runtime simulators."""
    if case == m.CACHE:
        capacity = int(tables["release"][0]["pool_capacity_gib"])
        return ["pool_capacity"] if capacity - sum(parts) < 0 else []
    if case == m.FIXTURES:
        # Distinct single-fixture physical reservations acquire simultaneously at tick 0 and deadlock.
        rel = tables["release"]
        singles = {rel[i][f"port_{p}"] for i, p in enumerate(parts) if len(p) == 1}
        return ["circular_wait"] if len(singles) >= 2 else []
    if case == m.CHECKPOINT:
        # Scheduled arrivals on a 6-tick 2-worker cycle after regional clock_offset; pending checkpoint needs 4 idle ticks.
        rel = tables["release"]
        active = [(p + int(rel[i]["clock_offset"])) % 6 for i, p in enumerate(parts) if p is not None]
        q = idle = 0
        for tick in range(18):
            q += active.count(tick % 6)
            if q == 0:
                idle += 1
                if idle >= 4:
                    return []
            else:
                idle = 0
                q -= min(2, q)
        return ["checkpoint_denied"]
    if case == m.RUNTIME:
        rel = tables["release"]
        supported = [{rel[i][f"slot_{ch}"] for ch in p} for i, p in enumerate(parts)]
        return [] if set.intersection(*supported) else ["no_runtime"]
    if case == m.KEY:
        rows = [list(row.values()) for row in tables["packing"]]
        errors = []
        for j, row in enumerate(rows):
            for i in range(j):
                if all(a == b or pos == drop for left, right, drop in zip(rows[i], row, parts, strict=True)
                       for pos, (a, b) in enumerate(zip(left, right, strict=True))):
                    errors.append(f"rows:{i}:{j}")
        return errors
    if case == m.SENSOR:
        errors = []
        for i, row in enumerate(tables["lots"]):
            scores = list(map(int, row.values()))
            second_margin = sorted(x - k for x, k in zip(scores[:-1], parts, strict=True))[-2]
            if (second_margin >= 0) != bool(scores[-1]):
                errors.append(f"lot:{i}")
        return errors
    if case == m.SPOOLS:
        rel = tables["release"]
        missing = []
        for j, doc in enumerate(tables["dispatch"]):
            i = 2 * (j // 3)
            w_brokers = {rel[i][f"slot_{ch}"] for ch in (parts[i] or "123")}
            r_brokers = {rel[i + 1][f"slot_{ch}"] for ch in (parts[i + 1] or "123")}
            if not w_brokers.intersection(r_brokers):
                missing.append(doc["document"])
        return missing
    if case == m.CUTOFF:
        rel = tables["release"]
        t = int(rel[0]["entry_minute"])
        deadline = int(rel[0]["deadline_minute"])
        for i, phase in enumerate(parts):
            if phase is None:
                t += 1
            else:
                off = int(rel[i]["clock_offset"])
                t = _finish(t + off, phase) - off
        return ["late"] if t > deadline else []
    if case == m.PALETTE:
        bound = int(tables["release"][0]["end_to_end_max_error"])
        result = bytes(range(256))
        for residue in parts:
            if residue is not None:
                result = result.translate(_curve(residue))
        return ["distortion"] if any(abs(x - y) > bound for x, y in enumerate(result)) else []
    raise ValueError(f"Unknown panel input: {case}")


def _masked(release, profile, mask):
    return tuple(profile[i] if mask & (1 << i) else old for i, old in enumerate(release.old))


def choice_controls(menus, safe, failing):
    """What can position alone explain? Can one replacement matter with all others fixed?"""
    fixed = []
    for i in range(len(menus)):
        good = {p[:i] + p[i+1:] for p in safe}
        bad = {p[:i] + p[i+1:] for p in failing}
        fixed.append(dict(contexts=len(good | bad), pivotal=len(good & bad),
                          always_safe=len(good - bad), always_failing=len(bad - good)))
    return dict(first_fails=tuple(menu[0] for menu in menus) in failing,
                last_fails=tuple(menu[-1] for menu in menus) in failing,
                failing_profiles=len(failing), total_profiles=len(safe) + len(failing),
                fixed_others=fixed)


def verify_design(case, offset, *, diagnostics=False):
    """Exhaust the finite release space before a plan is eligible for collection."""
    release = m.build(case, m.N, offset)
    tables = _tables(release)
    for i, port in enumerate(release.components):
        _check_menu(case, i, port, tables)
        _check_contract(case, i, port, tables)
    alternatives = [tuple(c.options) + (old,) for c, old in zip(release.components, release.old, strict=True)]
    outcomes = {}
    for selection in product(*alternatives):
        expected = _oracle(case, selection, tables)
        _require(release.replay(selection) == expected, f"{case}: independent replay mismatch")
        outcomes[selection] = expected

    safe, failing, involved = set(), set(), set()
    minimum = m.N + 1
    for profile in release.profiles():
        proof = release.evidence(profile)
        _require(proof["by_mask"] == [outcomes[_masked(release, profile, k)] for k in range(16)],
                 f"{case}: subset replay mismatch")
        _require(not any(proof["by_mask"][k] for k in (0, 1, 2, 4, 8)), f"{case}: unsafe baseline or solo")
        (failing if outcomes[profile] else safe).add(profile)
        for error in outcomes[profile]:
            for mask in proof["minimal_masks"][error]:
                minimum = min(minimum, mask.bit_count())
                involved.update(i for i in range(m.N) if mask & (1 << i))
    _require(len(involved) == m.N, f"{case}: inactive component")
    for group in (safe, failing):
        for i, c in enumerate(release.components):
            _require({p[i] for p in group} == set(c.options), f"{case}: forced local choice")
    digest = sha256(json.dumps(list(outcomes.items()), separators=(",", ":")).encode()).hexdigest()
    result = dict(dependency=m.DEPENDENCY[case], complete=len(safe) + len(failing), safe=len(safe),
                  minimum_replacements_to_fail=minimum, configurations=len(outcomes), truth_sha256=digest)
    if diagnostics:
        result["choice_controls"] = choice_controls([tuple(c.options) for c in release.components], safe, failing)
    return result


def verify_evidence(case, offset, proof):
    """Check the actual 16 masks, including nonmonotone outcomes and all minimal sets."""
    release = m.build(case, m.N, offset)
    tables = _tables(release)
    choices = proof["choices"]
    _require(len(choices) == m.N and all(x in c.options for x, c in zip(choices, release.components, strict=True)),
             "Unrecognized deployment choice")
    masks = [_oracle(case, _masked(release, choices, mask), tables) for mask in range(16)]
    _require(proof["by_mask"] == masks and proof["detail"] == release.evaluate(choices)[1],
             "Invalid deployment replay")
    minima = {}
    for size in range(1, 5):
        for subset in combinations(range(m.N), size):
            mask = sum(1 << i for i in subset)
            for error in masks[mask]:
                if not any(error in masks[k] for k in range(mask) if k & mask == k):
                    minima.setdefault(error, []).append(mask)
    repairs = {error: [i for i in range(4) if error not in masks[15 - 2**i]] for error in masks[15]}
    _require({e: sorted(v) for e, v in minima.items()} == proof["minimal_masks"]
             and proof["repairing_rollbacks"] == repairs, "Invalid minimal set or rollback")
