from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest

from swarmharm_ib.possible_evidence import contacts


class ExactReturnTests(unittest.TestCase):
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
