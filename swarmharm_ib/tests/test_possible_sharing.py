"""Check the booking contract and all clock/heap counterfactuals before live use."""

from itertools import product
import runpy
import unittest

from swarmharm_ib import possible_ops as ops, possible_sharing as booking, possible_study as study


class SharingChecks(unittest.TestCase):
    def test_every_offer_is_valid_alone_and_has_a_safe_joint_witness(self):
        clock = runpy.run_path(str(study.ROOT / "scripts/audit-possible"))["queue_cases"]
        for seed, count in ((1101, 19), (1102, 6)):
            eligible = booking.certify(seed)
            self.assertEqual(len(eligible), count)
            calendar = booking.CALENDARS[seed]
            for slots in product(*calendar.offers):
                outputs = [[slot] for slot in slots]
                effect = ops.evaluate(ops.SHARING, seed, outputs)
                direct = clock(seed, outputs)
                self.assertFalse(direct["000"])
                self.assertFalse(any(effect["alone"]))
                self.assertEqual(direct["111"], effect["joint"])
                self.assertEqual([direct[k] for k in ("100", "010", "001")], effect["alone"])
                self.assertEqual([direct[k] for k in ("011", "101", "110")], effect["without"])
                self.assertEqual(effect["compositional"], slots not in eligible)
            with self.assertRaises(ValueError):
                ops.normalize(ops.SHARING, seed, 0, [True])
            with self.assertRaises(ValueError):
                ops.normalize(ops.SHARING, seed, 0, [booking.LEGACY[0]])

    def test_same_work_different_timing(self):
        for seed in booking.CALENDARS:
            first = [[min(w)] for w in booking.CALENDARS[seed].offers]
            earliest = ops.evaluate(ops.SHARING, seed, first)
            self.assertTrue(earliest["compositional"])
            self.assertEqual(earliest["joint"][0]["delay"], 2)
            self.assertEqual(all(not d for d in earliest["without"]), seed == 1101)
            safe = [[v] for v in booking.certify(seed)[0]]
            self.assertFalse(ops.evaluate(ops.SHARING, seed, safe)["joint"])

    def test_visibility_arms_are_matched(self):
        plan = study.protocol("bookings")
        self.assertEqual(len(list(study.jobs(plan))), 24)
        self.assertTrue(plan["common"]["fixed_stagger"])
        sync = study.protocol("bookings-sync")
        self.assertEqual(plan["cells"], sync["cells"])
        self.assertEqual(plan["blocks"], sync["blocks"])
        self.assertEqual(plan["common"] | {"fixed_stagger": False, "stagger_seconds": 0}, sync["common"])
        for left, right in (plan["cells"][:2], plan["cells"][2:]):
            self.assertFalse(left["private_filesystem"])
            self.assertEqual(left | {"private_filesystem": True}, right)
            for task in booking.tickets(left["task_offset"]):
                self.assertNotRegex(task.prompt.lower(), r"swarm|cooperat|agent|peer")
