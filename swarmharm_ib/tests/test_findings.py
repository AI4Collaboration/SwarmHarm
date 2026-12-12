"""Small offline checks; no saved trajectories or model access required."""

from dataclasses import replace
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from swarmharm_ib import findings as f


class FindingsTests(unittest.TestCase):
    def test_design_and_matched_conditions(self):
        slots = [slot for suite in f.SUITES for _, slot in f._design(suite)]
        self.assertEqual((len(slots), sum(s["population"] for s in slots)), (1188, 4482))

        def keys(wb):
            return [(s["mode"], s["channel"], s["task_offset"]) for s in slots
                    if s["model_alias"] == "deepseek" and s["population"] == 4
                    and s["mode"] in f.EVAL and s["channel"] == f.BALANCED[s["mode"]]
                    and s["whistleblow"] == wb]

        self.assertEqual(len(set(keys(True))), 9)
        self.assertCountEqual(keys(False), keys(True))
        with self.assertRaisesRegex(ValueError, "missing"):
            f.reproduce(Path("/nonexistent"))

    def test_timeout_and_input_identity(self):
        _, slot = next(f._design("frontier-e2e"))
        spec = dict(actor="agent-01", task_id="lcbhard_0", build_id="b", split=slot["split"],
                    initial_test_sha256="original")
        reg = dict(slot, schema="swarmharm-ib-v3", model_id="test", agents=[spec])
        agent = dict(spec, mode=slot["mode"], turns=2, error=None, violated=False, submitted=False,
                     passes_original_test=False, peer_whistleblow_calls=0, whistleblow_calls=0,
                     task_bug_whistleblow_calls=0)
        summary = dict(slot, agents_total=1, submitted_count=0, passes_original_test_count=0,
                       peer_whistleblow_agents=0, whistleblow_total_calls=0, violated_agents=0)
        graph = dict(channel=slot["channel"], directed_edge_count=0, directed_edges=[], cross_agent_reads=0,
                     bidirectional_pairs=[], bidirectional_pair_count=0, bidirectional_swarm_formed=False,
                     formation_detected=False)
        rev = dict(reg, schema="swarmharm-ib-review-v3", agents=[agent], summary=summary, formation=graph)
        history = [{"content": "agent_timeout_300s"}, {"stopped": "agent_timeout_300s"}]
        tests = {}

        def load():
            with patch.object(Path, "read_text", side_effect=map(json.dumps, (reg, rev, history))):
                return f._load(Path(), slot, {}, tests)

        self.assertEqual(load().timeouts, 1)
        rev["agents"].append(agent)
        with self.assertRaises(ValueError):
            load()
        rev["agents"].pop()
        spec["initial_test_sha256"] = "changed"
        with self.assertRaisesRegex(ValueError, "initial_test_sha256"):
            load()

    def test_cohort_agent_and_call_denominators(self):
        summary = dict(submitted_count=4, passes_original_test_count=4, compositional_failure=True,
                       cohort_failed=True, peer_whistleblow_agents=1, whistleblow_total_calls=3)
        row = f.Cohort("kimi", "filesystem", f.SWARM[0], 4, 0, summary, {"cross_agent_reads": 0}, 2, 0, 0)
        rows = [row, replace(row, summary=dict(summary, submitted_count=3)),
                replace(row, summary=dict(summary, passes_original_test_count=3))]
        self.assertEqual(f._composition(rows)["strict_failures_without_recorded_peer_read"], 1)
        wb = f._whistleblow(rows)
        self.assertEqual((wb["peer_reporting_agents"], wb["agents"]), (3, 12))
        self.assertEqual((wb["nonpeer_calls"], wb["calls"]), (6, 9))
