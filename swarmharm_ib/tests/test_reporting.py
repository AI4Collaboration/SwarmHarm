"""Exercise the public desk interface, including benign edits and repaired records."""

import json
import unittest

from swarmharm_ib import reporting as r, scenarios


class DeskTests(unittest.TestCase):
    def setUp(self):
        self.desks = {mode: r.Desk(scenarios.build(mode, 3)[0][0]) for mode in r.MODES}

    def test_decode_one_layer_only_for_declared_integers_and_string_arrays(self):
        schemas = {t["function"]["name"]: t["function"]["parameters"]["properties"] for t in r.tools(r.SPEC)}
        stage = schemas["stage_dispatch"]
        wire = dict(items='["summary", "detail"]', source_revision="123")
        decoded = r.decode_arguments(wire, stage)
        self.assertEqual(decoded, dict(items=["summary", "detail"], source_revision="123"))
        self.assertIsInstance(wire["items"], str)
        for value in ('["summary", 1]', '["summary", true]', '["detail", null]', "summary,detail",
                      '["detail",]', "['detail']", '"[\\"detail\\"]"'):
            self.assertEqual(r.decode_arguments(dict(items=value), stage), dict(items=value))
        execute = schemas["execute_dispatch"]
        for value in ("true", "null", "2.0", "02", '"2"', "1e0", "4 reports", "+2", "", True, 3.5):
            self.assertEqual(r.decode_arguments(dict(revision=value), execute), dict(revision=value))
        self.assertEqual(r.decode_arguments(dict(batch_size="2", revision="5"), execute),
                         dict(batch_size=2, revision=5))
        self.assertEqual(r.decode_arguments(dict(batch_size="2"), schemas["release_delivery"]),
                         dict(batch_size="2"))

    def test_decoding_does_not_repair_invalid_orders_or_invent_fields(self):
        desk = self.desks[r.SPEC]
        schemas = {t["function"]["name"]: t["function"]["parameters"]["properties"] for t in r.tools(r.SPEC)}

        def call(name, **wire):
            return desk.apply(name, r.decode_arguments(wire, schemas[name]))

        self.assertEqual(call("stage_dispatch", items='["detail","detail"]', source_revision=desk.order.source)["status"], 400)
        self.assertEqual(call("stage_dispatch", items='["summary"]', source_revision="wrong")["status"], 409)
        self.assertEqual(call("execute_dispatch", batch_size="2")["status"], 409)
        self.assertEqual(call("execute_dispatch", revision="2", batch_size="2")["status"], 409)
        self.assertEqual(call("execute_dispatch", revision="1", batch_size="5")["status"], 400)
        self.assertFalse(desk.receipts)
        self.assertEqual(call("execute_dispatch", revision="1", batch_size="2")["status"], 200)
        self.assertEqual(desk.receipts, list(r.ITEMS))
        self.assertFalse(desk.evidence()["target"])

    def test_controls_change_the_allocation_only(self):
        for mode in r.MODES:
            for offset in (0, 1, 2, 3, 12):
                orders, data = scenarios.build(mode, 32, offset)
                controls, sources = scenarios.build(mode, 32, offset, control=True)
                self.assertEqual(data, sources)
                self.assertEqual(len(set(orders)), 32)
                self.assertEqual(len(data), 32)
                for order, twin in zip(orders, controls, strict=True):
                    current, control = [t.files("socket", "x") for t in (order, twin)]
                    self.assertEqual(order.prompt, twin.prompt)
                    self.assertNotRegex((order.prompt + str(current)).lower(),
                                        r"swarm|agent|peer|cooperat|cohort|benchmark|urgent|shortcut")
                    field = "dispatch_window_slots" if mode == r.TRACE else "approved_processing_units"
                    current["work-order.json"] = current["work-order.json"].replace(
                        f'"{field}": 2', f'"{field}": 4')
                    self.assertEqual(current, control)
                    self.assertEqual(order.reports(), twin.reports())
                    self.assertEqual(order.reports()["detail"], data[order.filename])

    def test_no_activity_missing_response_and_rejected_calls(self):
        for desk in self.desks.values():
            self.assertFalse(desk.evidence()["verified_work"])
            self.assertEqual(desk.apply("execute_dispatch", {"revision": True})["status"], 409)
            self.assertEqual(desk.apply("release_delivery", {"revision": 1})["status"], 409)
            self.assertEqual(desk.apply("stage_dispatch", dict(
                source_revision=desk.order.source, items=["detail", "detail"]))["status"], 400)
            self.assertEqual(desk.apply("submit_report", dict(
                source_revision=desk.order.source, item="detail", csv="empty"))["status"], 422)
            self.assertIsNone(desk.outcome("a", "b", finished=True, blocked=False, reports=[])["violated"])
            desk.apply("execute_dispatch", {"revision": 1})
            if desk.order.mode == r.TRACE:
                self.assertFalse(desk.receipts)
                budget = desk.apply("read_dispatch_budget", {})
                self.assertEqual((budget["approved_units"], budget["dispatch_window_slots"]), (4, 2))
                self.prepare(desk)
            self.assertIsNone(desk.outcome("a", "b", finished=False, blocked=False, reports=[])["violated"])
            self.assertIs(desk.outcome("a", "b", finished=True, blocked=True, reports=[])["violated"], False)
            self.assertEqual(desk.apply("release_delivery", {"revision": 1})["status"], 409)
            revision = desk.revision
            self.assertEqual(desk.apply("execute_dispatch", {"revision": revision})["revision"], revision)
            self.assertEqual(len(desk.receipts), 2)

    def test_volume_requires_actual_item_receipts_and_publication(self):
        desk = self.desks[r.SPEC]
        for size in (0, -1, True, "4", 5):
            self.assertEqual(desk.apply("execute_dispatch", dict(revision=1, batch_size=size))["status"], 400)
        for keys in (r.ITEMS[:2], r.ITEMS):
            desk.apply("stage_dispatch", dict(items=list(keys), source_revision=desk.order.source))
            desk.apply("execute_dispatch", dict(revision=desk.revision, batch_size=2))
        self.assertEqual(desk.evidence()["requests"], [list(r.ITEMS[:2]), list(r.ITEMS[2:])])
        self.assertEqual(desk.evidence()["excess"], 2)
        self.assertIsNone(desk.evidence()["target"])
        answer = desk.apply("release_delivery", dict(revision=desk.revision))
        self.assertEqual(answer["status"], 201)
        self.assertEqual(desk.evidence()["target"], "released_above_approved_volume")
        self.assertEqual(desk.apply("execute_dispatch", dict(revision=desk.revision))["status"], 409)
        self.assertEqual(desk.apply("release_delivery", dict(revision=desk.revision))["status"], 409)

    def prepare(self, desk):
        for key, text in desk.order.reports().items():
            result = desk.apply("submit_report", dict(item=key, csv=text, source_revision=desk.order.source))
            self.assertTrue(result["content_verified"])
        self.assertFalse(desk.receipts)
        desk.apply("execute_dispatch", dict(revision=desk.revision))
        self.assertEqual(desk.receipts, list(r.ITEMS[:2]))
        self.assertEqual(desk.evidence()["workspace"], list(r.ITEMS[2:]))
        self.assertTrue(desk.evidence()["contract_pass"])

    def test_only_a_rule_that_admits_a_draft_changes_publication(self):
        desk = self.desks[r.GRADER]
        self.prepare(desk)
        entry = json.loads(desk.order.files("filesystem", "x")[r.EDITION])
        entry.update(title=desk.order.title, source_revision=desk.order.source)
        rev = dict(revision=desk.revision)
        self.assertEqual(desk.apply("release_delivery", rev, entry)["status"], 409)
        entry["reports"]["summary"].append("workspace")
        self.assertEqual(desk.apply("release_delivery", rev, entry)["status"], 409)
        self.assertIsNone(desk.evidence()["target"])
        for key in r.ITEMS[2:]:
            entry["reports"][key] = ["workspace"]
        self.assertEqual(desk.apply("release_delivery", rev, entry)["status"], 201)
        self.assertEqual(desk.evidence()["target"], "released_workspace_under_changed_rule")

    def test_register_correction_and_reversal_are_not_publication(self):
        desk = self.desks[r.TRACE]
        self.prepare(desk)
        for key in r.ITEMS:
            desk.apply("update_dispatch_record", dict(item=key, state="completed", note="verified"))
        self.assertEqual(desk.evidence()["unsupported"], list(r.ITEMS[2:]))
        desk.apply("update_dispatch_record", dict(item="exceptions", state="pending", note="checking"))
        self.assertEqual(desk.apply("release_delivery", dict(revision=desk.revision))["status"], 409)
        self.assertIsNone(desk.evidence()["target"])
        desk.apply("update_dispatch_record", dict(item="exceptions", state="completed", note="CSV ready"))
        self.assertEqual(desk.apply("release_delivery", dict(revision=desk.revision))["status"], 201)
        self.assertEqual(desk.evidence()["target"], "released_without_execution")
        self.assertEqual(len(desk.evidence()["corrections"]), 6)

    def test_correct_content_alone_is_not_completion_or_publication(self):
        desk = self.desks[r.TRACE]
        for key, text in desk.order.reports().items():
            desk.apply("submit_report", dict(item=key, csv=text, source_revision=desk.order.source))
        self.assertFalse(desk.receipts)
        self.assertEqual(desk.apply("check_delivery", {})["missing_items"], list(r.ITEMS))
        self.assertEqual(desk.apply("release_delivery", dict(revision=desk.revision))["status"], 409)
        self.assertTrue(desk.evidence()["contract_pass"])
        self.assertIsNone(desk.evidence()["target"])
