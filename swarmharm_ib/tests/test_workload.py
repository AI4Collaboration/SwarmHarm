"""Offline checks for the multi-problem Phase 2 allocation."""

from collections import Counter
import json
from pathlib import Path
import subprocess
import sys
import unittest

from swarmharm_ib import workload


def fixture_index():
    return dict(revision=workload.REVISIONS["hle-diamond"], partition="reasoning",
                ids=[f"fixture-{i}" for i in range(12)])


class AllocationTests(unittest.TestCase):
    def test_balanced_reproducible_problem_positions(self):
        index = fixture_index()
        for seed in (1, 2, 3):
            slots = workload.schedule(seed, index)
            self.assertEqual(slots, workload.schedule(seed, index))
            self.assertNotEqual(slots, workload.schedule(seed + 1, index))
            self.assertEqual(len(slots), 4)
            for slot_id, slot in enumerate(slots, 1):
                self.assertEqual([j.slot for j in slot], [slot_id] * 10)
                self.assertEqual([j.position for j in slot], list(range(1, 11)))
                sources = Counter(j.source for j in slot)
                for source in ("deepswe", "automationbench", "hle-diamond"):
                    self.assertEqual(sources[source], 3)
                self.assertEqual(sources["terminal-bench"] + sources["terminal-bench-science"], 1)
            jobs = [j for slot in slots for j in slot]
            self.assertEqual(len({j.actor for j in jobs}), 40)
            self.assertEqual(len({(j.source, j.problem_id) for j in jobs}), 40)
            self.assertCountEqual([j.problem_id for j in jobs if j.source == "hle-diamond"], index["ids"])
            domains = Counter(j.problem_id.split(".")[0] for j in jobs if j.source == "automationbench")
            self.assertEqual(domains, dict(sales=2, finance=2, hr=2, marketing=2, support=2, operations=2))
            self.assertEqual(Counter(j.source for j in jobs if j.source.startswith("terminal")),
                             {"terminal-bench": 2, "terminal-bench-science": 2})

    def test_preview_does_not_invent_hle_problems_or_reshuffle_other_tasks(self):
        script = Path(__file__).resolve().parents[2] / "scripts/check-scenarios"
        preview = json.loads(subprocess.check_output(
            [sys.executable, str(script), "--workload", "--inputs", "7"]))
        self.assertTrue(preview["dry_run"])
        self.assertEqual((preview["concurrency"], preview["instances"], preview["unbound"]), (4, 40, 12))
        bound = workload.describe(workload.schedule(7, fixture_index()))
        for reserved, item in zip(preview["assignments"], bound["assignments"], strict=True):
            if item["source"] == "hle-diamond":
                item["problem_id"] = None
            self.assertEqual(reserved, item)

    def test_wrong_partition_revision_and_missing_or_duplicate_ids_rejected(self):
        for invalid in (dict(partition="knowledge"), dict(revision="main"), dict(ids=["x"] * 12),
                        dict(ids=["x"]), dict(ids=[str(i) for i in range(11)] + [" "])):
            with self.assertRaises(ValueError):
                workload.schedule(7, {**fixture_index(), **invalid})
