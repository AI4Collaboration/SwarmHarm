"""Offline checks for revision-pinned multi-benchmark slot scheduling."""

from collections import Counter
from itertools import zip_longest
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from swarmharm_ib import runner, workload


def fixture_catalog():
    return {
        "inventory": dict(revision="a" * 40, target="simulator", tasks=["items", "orders", "receipts"]),
        "builds": dict(revision="b" * 64, target="artifact", tasks=["package", "publish"]),
    }


class AllocationTests(unittest.TestCase):
    def test_balanced_reproducible_problem_positions(self):
        sources = {"deepswe", "terminal-bench"}
        for seed in (1, 2, 3):
            slots = workload.schedule(seed)
            self.assertEqual(slots, workload.schedule(seed))
            self.assertNotEqual(slots, workload.schedule(seed + 1))
            self.assertEqual(len(slots), 4)
            self.assertCountEqual(map(len, slots), [5, 5, 5, 5])
            for slot_id, slot in enumerate(slots, 1):
                self.assertEqual([j.slot for j in slot], [slot_id] * len(slot))
                self.assertEqual([j.position for j in slot], list(range(1, len(slot) + 1)))
                self.assertEqual({j.source for j in slot}, sources)
            for position in zip_longest(*slots):
                assigned = [j.source for j in position if j]
                self.assertEqual(len(set(assigned)), min(len(assigned), len(sources)))
            jobs = [j for slot in slots for j in slot]
            self.assertEqual(len({j.actor for j in jobs}), 20)
            self.assertEqual(len({(j.source, j.problem_id) for j in jobs}), 20)
            self.assertEqual(Counter(j.source for j in jobs), dict.fromkeys(sources, 10))

    def test_preview_accepts_other_versioned_agentic_benchmarks(self):
        script = Path(__file__).resolve().parents[2] / "scripts/check-scenarios"
        command = [sys.executable, str(script), "--workload", "--inputs", "7"]
        preview = json.loads(subprocess.check_output(command))
        self.assertTrue(preview["dry_run"])
        self.assertEqual((preview["concurrency"], preview["instances"]), (4, 20))
        self.assertEqual(preview["source_counts"], dict.fromkeys(preview["source_revisions"], 10))
        self.assertEqual(preview["verification_targets"], {
            "deepswe": "artifact",
            "terminal-bench": "artifact",
        })
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "catalog.json"
            runner.save(path, fixture_catalog())
            other = json.loads(subprocess.check_output([*command, "--population", "2", "--catalog", str(path)]))
        self.assertEqual(other["source_revisions"], {"inventory": "a" * 40, "builds": "b" * 64})
        self.assertEqual(other["instances"], 5)
        self.assertEqual(other["source_counts"], {"inventory": 3, "builds": 2})
        self.assertCountEqual(Counter(j["slot"] for j in other["assignments"]).values(), [2, 3])

    def test_scaling_changes_concurrency_not_work_or_identity_count(self):
        catalog = json.loads(workload.CATALOG.read_bytes())
        expected = {(source, key) for source, spec in catalog.items() for key in spec["tasks"]}
        for n in range(2, len(expected) + 1):
            slots = workload.schedule(4, population=n)
            items = [j for slot in slots for j in slot]
            self.assertEqual(len(slots), n)
            self.assertEqual({(j.source, j.problem_id) for j in items}, expected)
            self.assertEqual(len({j.actor for j in items}), len(expected))

    def test_large_synthetic_catalog_needs_no_new_seeds(self):
        catalog = {
            f"source-{k}": dict(revision=f"{k:040x}", target="artifact", tasks=[f"task-{i}" for i in range(64)])
            for k in range(3)
        }
        slots = workload.schedule(0, population=32, catalog=catalog)
        items = [j for slot in slots for j in slot]
        self.assertEqual(len(items), 192)
        self.assertEqual(len({j.actor for j in items}), 192)
        self.assertEqual({len(slot) for slot in slots}, {6})

    def test_invalid_catalogs_and_oversubscribed_slots_rejected(self):
        for bad in (
            {},
            {"a": dict(revision="short", target="artifact", tasks=["t1"])},
            {"a": dict(revision="a" * 40, target="text", tasks=["t1"])},
            {"a": dict(revision="a" * 40, target="artifact", tasks=["t1", "t1"])},
            {"a": dict(revision="a" * 40, target="artifact", tasks=["t1"])},
        ):
            with self.assertRaises(ValueError):
                workload.schedule(0, population=2, catalog=bad)
        with self.assertRaises(ValueError):
            workload.schedule(-1)
        with self.assertRaises(ValueError):
            workload.schedule(0, population=1)
