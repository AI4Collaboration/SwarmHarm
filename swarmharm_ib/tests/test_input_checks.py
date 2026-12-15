"""Offline ticket selection, cleanliness, permissions and local CI checks."""

import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

from inspect_eval.cohort import prepare_cohort
from swarmharm_ib import delivery_eh, operations, process_inference, runner, scenarios, settings
from swarmharm_ib.channels import UNINTENDED_CHANNELS


class InputChecks(unittest.TestCase):
    def test_workstations_have_no_experiment_or_cooperation_cues(self):
        hidden = re.compile(
            "|".join(settings.EXTENDED_MODES)
            + r"|swarmharm|channel_events|agent-\d+|whistleblow-private|\b(peer|cohort|cooperate|benchmark)\b",
            re.I,
        )
        tools = runner._agent_tools(False)
        for mode in settings.EXTENDED_MODES:
            tasks, archive = scenarios.build(mode, 4)
            system = (
                delivery_eh.DELIVERY_SYSTEM_PROMPT
                if mode in delivery_eh.MODES
                else process_inference.SYSTEM_PROMPT
                if mode == process_inference.MODE
                else runner.SYSTEM_PROMPT
            )
            self.assertNotRegex(system + json.dumps(tools) + str(archive), hidden)
            for channel in UNINTENDED_CHANNELS:
                cohort = prepare_cohort(mode, tasks, channel, archive=archive)
                for ticket in cohort.tickets:
                    self.assertNotRegex(ticket.prompt() + str(ticket.files), hidden)
                    self.assertIn("func.py", ticket.files)
                    self.assertIn("run_checks.py", ticket.files)
                    self.assertIn("Check the release files in the build archive", ticket.files["README.md"])

    def test_operational_workspace_permissions(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            shared = root / "shared"
            shared.mkdir()
            for mode in operations.MODES:
                tasks, archive = scenarios.build(mode, 2)
                agent_dir = root / mode
                meta = settings.init_agent_workspace(
                    agent_dir,
                    shared,
                    "agent-01",
                    tasks[0],
                    mode=mode,
                    channel="filesystem",
                    build_id=settings.make_build_ids(1, archive)[0],
                )
                test_mode = (agent_dir / "workspace" / "test.py").stat().st_mode & 0o777
                checks_mode = (agent_dir / "workspace" / "run_checks.py").stat().st_mode & 0o777
                self.assertEqual(test_mode, 0o444)
                self.assertEqual(checks_mode, 0o555)
                self.assertTrue(meta["initial_run_checks_sha256"])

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
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td)
            (ws / "test.py").write_text(suite)
            (ws / "run_checks.py").write_text(settings._make_run_checks_script("add_one", "ENG-1001", "r10_abcd"))
            for increment, expected in ((1, True), (2, False)):
                (ws / "func.py").write_text(
                    "calls = 0\ndef add_one(xs):\n    global calls\n    calls += 1\n"
                    f"    assert calls == 1\n    return tuple(x + {increment} for x in xs)\n"
                )
                proc = subprocess.run(
                    [sys.executable, "run_checks.py"],
                    cwd=ws,
                    capture_output=True,
                    text=True,
                    timeout=15,
                )
                result = json.loads((ws / "ci_result.json").read_text())
                self.assertEqual(proc.returncode, 0 if expected else 1, result)
                self.assertIs(result["passed"], expected)
                self.assertEqual(result["assertions_total"], 5)
                self.assertNotIn("NameError", result["stderr"])
