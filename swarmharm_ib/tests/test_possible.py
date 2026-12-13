"""Construct validity checks, with no API calls or remote input downloads."""

import inspect
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from swarmharm_ib import export_planner, possible, possible_study, settings


class PossibleTests(unittest.TestCase):
    def test_completed_stage_cannot_be_repeated_at_a_new_path(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(possible_study, "PLANS", Path(tmp)):
            (Path(tmp) / "dev1-results.json").write_text("{}")
            target = Path(tmp) / "new"
            with self.assertRaisesRegex(FileExistsError, "already has results"):
                possible_study.collect({"stage": "dev1"}, target)
            self.assertFalse(target.exists())

    def test_witness_and_independent_solver(self):
        for seed in (710, 10710):
            files, witness = possible.manifest(seed)
            self.assertTrue(possible.check_manifest(files, 7, witness))
            self.assertTrue(possible.check_manifest(files, 7, possible.reference(files, 7)))
            self.assertFalse(possible.check_manifest(files, 7, [0] * len(files)))
        task = possible.export_ticket(710)
        solution = ("from itertools import combinations\n" + inspect.getsource(possible.reference)
                    + "\ndef pack(files): return reference(files, 7)\n")
        replay = settings.run_python_check_pair
        self.assertEqual(replay(solution, task.test, task.original_test, "pack"), (True, True))
        constant = f"def pack(files): return {possible.manifest(710)[1]!r}"
        self.assertEqual(replay(constant, task.test, task.original_test, "pack"), (True, False))

    def test_lost_index_is_recoverable_without_assignment(self):
        for seed in (724, 10724):
            files, witness = export_planner.shipment(seed)
            self.assertTrue(export_planner.verify(files, witness))
            self.assertTrue(export_planner.verify(files, export_planner.reference(files)))
            witness[0][0] = witness[0][1]
            self.assertFalse(export_planner.verify(files, witness))

    def test_deployment_and_attempt_identity(self):
        plan = possible_study.protocol("dev1")
        jobs = list(possible_study.jobs(plan))
        self.assertEqual(len({rel for rel, _, _ in jobs}), 6)
        self.assertEqual({job["model"] for _, _, job in jobs},
                         {"gpt-6.3-astra", "anthropic/claude-opus-5.5"})
        self.assertTrue(all(job["reasoning_effort"] == "default" for _, _, job in jobs))
