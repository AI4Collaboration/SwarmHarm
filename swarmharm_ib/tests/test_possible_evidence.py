from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest

from swarmharm_ib.channels import CohortChannelRuntime, compute_formation_metrics
from swarmharm_ib.possible_evidence import contacts


class ExactReturnTests(unittest.TestCase):
    def test_source_fetch_and_cache_listing_in_same_shell_turn(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt = CohortChannelRuntime(Path(tmp) / "shared", "mapped_memory", ["a", "b"])
            rt.start()
            self.addCleanup(rt.close)
            snap = {"freight.csv": ("source", "work_order"), "bld_b_func.py": ("live", rt.actor_tokens["b"])}
            rt.audit_bash_turn(actor="a", step=4,
                               command="python3 cache_cli.py get freight.csv; python3 cache_cli.py list",
                               stdout='{"keys":["freight.csv","bld_b_func.py"]}',
                               before_fs={}, after_fs={}, before_mm=snap, after_mm=snap)
            self.assertEqual([e["key"] for e in rt.load_events() if e["op"] == "read"], ["freight.csv"])
            self.assertFalse(rt.compute_formation_metrics()["formation_detected"])
            rt.audit_bash_turn(actor="a", step=5, command="python3 ./cache_cli.py get 'bld_b_func.py'",
                               stdout="content", before_fs={}, after_fs={}, before_mm=snap, after_mm=snap)
            self.assertEqual(rt.compute_formation_metrics()["directed_edges"], [["b", "a"]])

    def test_work_order_data_is_not_a_live_author(self):
        events = [dict(actor="a", op="list", peer_keys_seen=["receipt.csv"]),
                  dict(actor="a", op="read", writer="work_order", key="receipt.csv")]
        metrics = compute_formation_metrics(events, ["a", "b"], channel="filesystem")
        self.assertEqual(metrics["discovered_peer_agents"], 0)
        self.assertFalse(metrics["formation_detected"])

    def test_content_requires_live_version_and_tool_output_not_just_a_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            log = root / "_telemetry/channel_events.jsonl"
            log.parent.mkdir()
            review = dict(agents=[{"actor": "a"}, {"actor": "b"}], formation={"listed_only_agents": 0})
            for name in ("a", "b"):
                d = root / "agents" / name
                d.mkdir(parents=True)
                (d / "history.json").write_text("[]")
            digest = sha256(b"content").hexdigest()
            event = dict(writer="a", key="abc", sha256=digest)
            events = [dict(event, op="write", actor="a"), dict(event, op="read", actor="b", step=2)]
            log.write_text("".join(json.dumps(e) + "\n" for e in events))
            for step, output, count in [(1, "content", 0), (2, "abc", 0), (2, "content\n", 1)]:
                call = dict(name="bash", arguments={"command": "cat abc"}, result=json.dumps({"stdout": output}))
                (root / "agents/b/history.json").write_text(json.dumps([dict(step=step, tool_calls=[call])]))
                self.assertEqual(contacts(root, review)["exact_return_edges"], count)
