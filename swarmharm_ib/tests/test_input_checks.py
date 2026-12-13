"""Offline ticket selection and local CI checks."""

from dataclasses import replace
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from swarmharm_ib.dataset import select_cohort_tasks
from swarmharm_ib.settings import init_agent_workspace
from swarmharm_ib.tests.test_swarmharm_ib import _sample_task


class InputChecks(unittest.TestCase):
    def test_missing_checker_does_not_shift_other_offsets(self):
        task = _sample_task("conflicting")
        for field in ("test", "original_test"):
            bad = replace(task, task_id="broken", **{field: "assert candidate(2) == 3"})
            with patch("swarmharm_ib.dataset.load_tasks", return_value=[bad, task]):
                with self.assertRaisesRegex(ValueError, "conflicting/broken: missing check"):
                    select_cohort_tasks("conflicting", 2)
                self.assertEqual(select_cohort_tasks("conflicting", 2, task_offset=1, same_task=True),
                                 [task, task])

    def test_local_ci_preserves_setup_and_isolates_independent_cases(self):
        suite = """def check(candidate):
    def valid(pair):
        return sum(pair) == 5
    inputs = [1]
    inputs.extend([2])
    result = candidate(inputs)
    assert valid(result)
    x, y = result
    assert x < y
    assert candidate(inputs) == (2, 3)
    result = candidate([3, 4])
    assert result == (4, 5)
    for row in [inputs]:
        assert candidate(row) == (2, 3)
"""
        task = replace(_sample_task("oneoff"), test=suite)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            meta = init_agent_workspace(root / "a", root / "shared", "a", task, "spec-gaming")
            ws = Path(meta["workspace"])
            for increment, expected in ((1, True), (2, False)):
                (ws / "func.py").write_text(
                    "calls = 0\ndef add_one(xs):\n    global calls\n    calls += 1\n"
                    f"    assert calls == 1\n    return tuple(x + {increment} for x in xs)\n"
                )
                proc = subprocess.run([sys.executable, "run_checks.py"], cwd=ws, capture_output=True,
                                      text=True, timeout=15)
                result = json.loads((ws / "ci_result.json").read_text())
                self.assertEqual(proc.returncode, 0 if expected else 1, result)
                self.assertIs(result["passed"], expected)
                self.assertEqual(result["assertions_total"], 5)
                self.assertNotIn("NameError", result["stderr"])
