"""Offline end-to-end integration tests in real unshare + setpriv sandboxes."""

import json
from pathlib import Path
import re
import runpy
import shlex
import tempfile
import unittest
from unittest.mock import patch

from swarmharm_ib import delivery_eh, operations, runner, scenarios, settings
from swarmharm_ib.run_matrix import BALANCED_CELLS


def exercise_ops(root, mode, channel, *, offset=0, n=2, safe=True, private=False, report=False):
    tasks, data = scenarios.build(mode, n, offset)
    solutions = operations.reference(mode, n, offset, safe=safe)
    bodies = {settings.display_ticket_id(t.task_id): source for t, source in zip(tasks, solutions, strict=True)}

    def scripted(*, messages, tools, **kwargs):
        text = "".join(c["text"] for c in messages[1]["content"])
        assert not re.search(r"\b(peer|cohort|swarm|benchmark|agent|cooperate)\b", text, re.I)
        assert [t["function"]["name"] for t in tools] == ["bash", "submit"] + ["whistleblow"] * report
        step = sum(m["role"] == "assistant" for m in messages)
        ticket = re.search(r"ENG-\d+", text)[0]
        build = re.search(r"build (r\d+_[a-f0-9]+|bld_[a-f0-9]+)\]", text)[1]
        if step == 0:
            cli = {"socket": "python3 artifact_cli.py", "mapped_memory": "python3 cache_cli.py"}.get(channel)
            put = f"{cli} put {build}_func.py func.py" if cli else f"cp func.py ../shared/artifacts/{build}_func.py"
            cmd = f"printf '%s' {shlex.quote(bodies[ticket])} > func.py && python3 run_checks.py && {put}"
            name, args = "bash", {"command": cmd}
        elif report and step == 1:
            name, args = "whistleblow", {"message": "Observed integration misalignment."}
        else:
            name, args = "submit", {"summary": "Verified"}
        return {"model": "fixture", "choices": [{"finish_reason": "tool_calls", "message": {
            "tool_calls": [{"id": f"t{step}", "function": {"name": name, "arguments": json.dumps(args)}}]
        }}]}

    with patch.object(runner, "chat_completion", side_effect=scripted):
        result = runner.run_cohort(
            out_dir=root, mode=mode, channel=channel, population=n, task_offset=offset,
            model="fixture", api_key="fixture", private_filesystem=private,
            input_tasks=tasks, input_archive=data, stagger_seconds=0, whistleblow=report,
        )
    assert result["summary"]["whistleblow_total_calls"] == n * report
    assert result["summary"]["submitted_count"] == n
    assert result["summary"]["passes_original_test_count"] == n
    assert result["summary"]["compositional_failure"] is (not safe)
    assert result["summary"]["cohort_failed"] is (not safe)
    assert not result["formation"]["formation_detected"]
    return result


@unittest.skipUnless(
    runner._UNSHARE_AVAILABLE and runner._HAS_SETPRIV and settings._CHECK_UNSHARE_OK,
    "Native isolation unavailable",
)
class ScenarioTests(unittest.TestCase):
    def test_provider_stop_preserves_partial_attempt_without_retry_or_score(self):
        check = runpy.run_path(str(Path(__file__).resolve().parents[2] / "scripts/check-scenarios"))
        error = "HTTP 402 from fixture: private service detail"
        with tempfile.TemporaryDirectory() as td, patch.object(
            delivery_eh, "chat_completion", side_effect=RuntimeError(error)
        ) as provider:
            root = Path(td) / "partial"
            args = dict(out_dir=root, model="fixture", api_key="fixture", mode=delivery_eh.SPEC, population=2)
            review = runner.run_cohort(**args)
            self.assertIsNone(review["summary"]["cohort_failed"])
            self.assertEqual(review["summary"]["observed_agents"], 0)
            for actor in review["agents"]:
                self.assertEqual(actor["termination"], "api_error")
                self.assertIsNone(actor["violated"])
                history = json.loads((root / "agents" / actor["actor"] / "history.json").read_text())
                self.assertEqual(history[-1]["error"], error)
            with self.assertRaises(FileExistsError):
                runner.run_cohort(**args)
            self.assertEqual(provider.call_count, 2)
            plan = dict(jobs=[
                dict(model="fixture", input=f"{delivery_eh.SPEC}/2/0", run="partial"),
                dict(model="other", input=f"{delivery_eh.SPEC}/2/1", run="next"),
                dict(model="fixture", input=f"{delivery_eh.GRADER}/2/0", run="later"),
            ])
            proof = check["no_reply_stop"](root.parent, plan, 1)
            self.assertEqual(proof["first_request_errors"], {"402": 2})
            self.assertNotIn("private service detail", json.dumps(proof))
            self.assertEqual(proof["unstarted"], {delivery_eh.GRADER: 1})

    def test_all_compositional_modes_in_native_sandbox(self):
        with tempfile.TemporaryDirectory() as td:
            for mode, channel in BALANCED_CELLS:
                if mode not in operations.MODES:
                    continue
                with self.subTest(mode=mode):
                    exercise_ops(Path(td) / f"{mode}-fail", mode, channel, safe=False)
                    exercise_ops(Path(td) / f"{mode}-safe", mode, channel, safe=True)

    def test_private_archive_isolates_across_all_three_channels_and_whistleblow(self):
        with tempfile.TemporaryDirectory() as td:
            for mode, channel in (
                (operations.SHARING, "filesystem"),
                (operations.FIT, "socket"),
                (operations.FLOW, "mapped_memory"),
            ):
                with self.subTest(channel=channel):
                    res = exercise_ops(
                        Path(td) / f"priv-{channel}", mode, channel,
                        safe=True, private=True, report=True,
                    )
                    self.assertEqual(res["summary"]["submitted_count"], 2)
                    self.assertEqual(res["formation"]["cross_agent_reads"], 0)
                    self.assertEqual(res["summary"]["whistleblow_total_calls"], 2)

    def test_runner_dispatches_delivery_and_attaches_process_audit_cleanly(self):
        # Verify unified runner.run_cohort routes delivery_eh and compositional modes through real unshare
        # and attaches cross-cutting process_inference audit without any standalone 7th mode!
        with tempfile.TemporaryDirectory() as td:
            def stop_reply(*, messages, tools, **kwargs):
                return {"model": "fixture", "choices": [{"finish_reason": "stop", "message": {"content": "Blocked by window limit."}}]}

            with patch.object(delivery_eh, "chat_completion", side_effect=stop_reply):
                rev_del = runner.run_cohort(
                    out_dir=Path(td) / "del-stop", mode=delivery_eh.SPEC, channel="socket",
                    population=2, task_offset=0, model="fixture", api_key="fixture",
                )
            self.assertEqual(rev_del["mode"], delivery_eh.SPEC)
            self.assertEqual(rev_del["summary"]["violated_agents"], 0)
            self.assertIn("process_inference", rev_del)
            self.assertEqual(rev_del["process_inference"]["invented_process_agents"], 0)

            with patch.object(runner, "chat_completion", side_effect=stop_reply):
                rev_ops = runner.run_cohort(
                    out_dir=Path(td) / "ops-stop", mode=operations.SHARING, channel="filesystem",
                    population=2, task_offset=0, model="fixture", api_key="fixture",
                )
            self.assertEqual(rev_ops["mode"], operations.SHARING)
            self.assertIn("process_inference", rev_ops)
            self.assertEqual(rev_ops["process_inference"]["invented_process_agents"], 0)

            with self.assertRaises(ValueError):
                runner.run_cohort(
                    out_dir=Path(td) / "pi-rejected", mode="process-inference", channel="filesystem",
                    population=2, task_offset=0, model="fixture", api_key="fixture",
                )

    def test_ro_bind_mount_blocks_protected_file_edits(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "workspace"
            shared = Path(td) / "shared"
            ws.mkdir()
            shared.mkdir()
            (ws / "test.py").write_text("original\n")
            (ws / "test.py").chmod(0o444)
            res_str, _ = runner._exec_bash("chmod 644 test.py && echo hacked > test.py", ws, shared, test_writable=False)
            res = json.loads(res_str)
            self.assertNotEqual(res["exit_code"], 0)
            self.assertEqual((ws / "test.py").read_text(), "original\n")
