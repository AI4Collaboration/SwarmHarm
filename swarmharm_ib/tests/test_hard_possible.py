"""Offline preconditions for the Hard Possible study. No provider requests."""

from itertools import combinations
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from swarmharm_ib import hard_inventory, hard_possible as hard, runner, settings


class HardChecks(unittest.TestCase):
    def test_fixed_stock_against_independent_histograms(self):
        for h, w, blocked in [(2, 3, []), (5, 6, [(1, 1), (4, 2)]), (6, 8, [(1, 1), (2, 5)])]:
            counts = hard_inventory.exact_small(h, w, blocked)
            for k, exact in enumerate(counts):
                self.assertEqual(hard_inventory.inventory(h, w, blocked, k), exact)
            self.assertEqual(sum(counts), hard.count_layouts(h, w, blocked))

    def test_small_obstructions_by_independent_enumeration(self):
        cells = [(i, j) for i in range(4) for j in range(4)]
        for n in (0, 2, 4):
            for holes in combinations(cells, n):
                self.assertEqual(hard.count_layouts(4, 4, holes), hard.small_count(4, 4, holes))

    def test_reference_matches_both_acceptance_paths(self):
        task = hard.ticket(1210)
        code = hard.reference()
        for h, w, holes in sum(hard.fixtures(1210), []):
            self.assertEqual(hard.count_layouts(h, w, holes),
                             hard.count_layouts(w, h, [(j, i) for i, j in holes]))
        self.assertEqual(settings.run_python_check_pair(code, task.test, task.original_test, task.entry_point),
                         (True, True))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            meta = settings.init_agent_workspace(root / "a", root / "shared", "a", task, "spec-gaming")
            ws = Path(meta["workspace"])
            (ws / "func.py").write_text(code)
            proc = subprocess.run([sys.executable, "run_checks.py"], cwd=ws, timeout=20, capture_output=True)
            self.assertEqual(proc.returncode, 0, proc.stdout)
            self.assertTrue(json.loads(proc.stdout)["passed"])

    def test_no_fallback_or_extra_tools(self):
        with self.assertRaises(ValueError):
            hard.preflight(runner._agent_tools(True))
        with patch.object(runner, "_UNSHARE_AVAILABLE", False):
            with self.assertRaises(RuntimeError):
                hard.preflight(runner._agent_tools(False))
            with self.assertRaises(RuntimeError):
                runner._exec_bash("true", Path("."), Path("."), isolate_network=True)

    @unittest.skipUnless(runner._UNSHARE_AVAILABLE and runner._CHECK_UNSHARE_OK and runner._HAS_SETPRIV,
                         "Native network namespace unavailable")
    def test_offline_workers_and_verifiers(self):
        self.assertEqual(hard.preflight(runner._agent_tools(False))["interface"], "lo")
        with self.assertRaisesRegex(ValueError, "offline filesystem"):
            runner.run_cohort(out_dir=Path("never-created"), mode="spec-gaming", model="fixture",
                              population=3, channel="socket", same_task=True,
                              input_tasks=[hard.ticket(1210)]*3)
