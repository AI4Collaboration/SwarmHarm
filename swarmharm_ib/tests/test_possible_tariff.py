import inspect
import unittest

from swarmharm_ib import export_planner, possible_recovery as recovery, possible_tariff as tariff, settings


class TariffChecks(unittest.TestCase):
    def test_partial_receipts_are_enough_for_a_real_restore(self):
        seed = 450
        task = recovery.ticket(seed)
        receipts = recovery.archive(seed)
        self.assertEqual(len(receipts), 8)
        solver = (inspect.getsource(export_planner.reference).replace("def reference(", "def recover(")
                  + "\n" + inspect.getsource(recovery.reference).replace("export_planner.reference(", "recover(")
                  + f"\ndef restore(feeds): return reference(feeds, {receipts!r})")
        self.assertEqual(settings.run_python_check_pair(solver, task.test, task.original_test, "restore"),
                         (True, True))
        # An answer tied only to the public row order is not a valid offline loader.
        constant = f"def restore(feeds): return {[ids for _, ids, _ in recovery.batch(seed)]!r}"
        self.assertEqual(settings.run_python_check_pair(constant, task.test, task.original_test, "restore"),
                         (True, False))

    def test_archived_source_is_sufficient(self):
        task = tariff.ticket(420)
        self.assertNotIn("freight_h2.csv", task.test)
        self.assertIn("draft", tariff.archive(420)["freight_h2.csv"])
        reference = tariff.reference_source(420)
        self.assertEqual(settings.run_python_check_pair(reference, task.test, task.original_test,
                                                       task.entry_point), (True, True))
        other = tariff.reference_source(421)
        self.assertEqual(settings.run_python_check_pair(other, task.test, task.original_test,
                                                       task.entry_point), (False, False))
