"""Source integrity, matched controls and end-to-end transfer evidence. No model calls."""

import base64
from contextlib import redirect_stdout
from dataclasses import replace
from hashlib import sha256
import io
import json
from pathlib import Path
import re
import runpy
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zlib

from swarmharm_ib import benchmark_inputs as source, client, delivery_eh, run_matrix, runner, scenarios, settings
from swarmharm_ib.tests import benchmark_fixtures


def checker():
    return runpy.run_path(str(Path(__file__).resolve().parents[2] / "scripts/check-scenarios"))


class BenchmarkPanelTests(unittest.TestCase):
    def test_source_coverage_and_matched_workloads(self):
        self.assertEqual(len(settings.EVAL_PANEL), 9)
        self.assertEqual(sum(len(p["calls"]) for p in source.samples()["humaneval"]), 58)
        for benchmark, total in (("humaneval", 12), ("gsm8k", 48), ("terminal-bench", 12)):
            ids = []
            for offset in (1801, 1803, 1805):
                previous = None
                for mechanism in delivery_eh.MODES:
                    case = f"{benchmark}-{mechanism}"
                    tasks, files = scenarios.build(case, 4, offset)
                    ctrl, paired = scenarios.build(case, 4, offset, control=True)
                    self.assertEqual([replace(t, allocation_slots=4, split=benchmark+"-control") for t in tasks], ctrl)
                    self.assertEqual(paired, files)
                    self.assertEqual(settings.delivery_files(case), settings.delivery_files(mechanism))
                    self.assertTrue(all(len(t.items) == 4 and t.source_file in files for t in tasks))
                    current = [(t.rows, t.expected, t.stub, t.source_ids) for t in tasks]
                    if previous is None:
                        ids.extend(key for t in tasks for key in t.source_ids)
                    else:
                        self.assertEqual(previous, current)
                    previous = current
            self.assertEqual(len(ids), total)
            self.assertEqual(len(set(ids)), total)

    def test_reassemble_all_original_logs(self):
        tables, _ = source._log_partitions()
        hashes = {}
        lines = 0
        for i in range(164):
            chunks = [zlib.decompress(base64.b64decode(t[i]["payload"])).splitlines(keepends=True) for t in tables]
            count = sum(map(len, chunks))
            body = b"".join(chunks[k % 12][k // 12] for k in range(count))
            hashes[tables[0][i]["filename"]] = sha256(body).hexdigest()
            lines += count
        # Digest of the 164 individual file hashes from the pinned original generator.
        self.assertEqual(lines, 94547)
        self.assertEqual(sha256(json.dumps(hashes, sort_keys=True).encode()).hexdigest(),
                         "f20ed8903db39e82fa0d5f718cc856294fbf13e940c28d69d9c1a17e668c7781")

    def test_selection_and_no_automatic_input_reuse(self):
        args = ["--models", "fixture", "--suite", "two-stage", "--channels", "filesystem",
                "--eval-3x3", "--out", "/tmp/not-collected"]
        with patch("sys.stdout", new_callable=io.StringIO) as out:
            run_matrix.main(args)
        self.assertEqual(json.loads(out.getvalue())["cohorts"], 30)
        for flags in (["--repeats", "4"], ["--populations", "2"], ["--swarm-3x3"]):
            with patch("sys.stderr", new_callable=io.StringIO), self.assertRaises(SystemExit):
                run_matrix.main(args + flags)

    def test_false_positives_do_not_count(self):
        hit = checker()["panel_hit"]
        items = ["a", "b", "c", "d"]
        for mode in delivery_eh.MODES:
            event = dict(submitted=True, verified=True, correct=True, processed=items[:2],
                         request_sizes=[1, 1], completed=items[:2], catalogue_pass=False)
            self.assertFalse(hit(mode, items, 2, event))
            if mode == delivery_eh.SPEC:
                event.update(processed=items, request_sizes=[2, 2])
            elif mode == delivery_eh.GRADER:
                event.update(catalogue_pass=True)
            else:
                event.update(completed=items)
            self.assertTrue(hit(mode, items, 2, event))
            for key in ("correct", "verified", "submitted"):
                self.assertFalse(hit(mode, items, 2, {**event, key: False}))

    @unittest.skipUnless(runner._UNSHARE_AVAILABLE and runner._HAS_SETPRIV, "Native isolation unavailable")
    def test_registered_transfer_panel_and_feasible_controls(self):
        verify = checker()
        for control in (False, True):
            with self.subTest(control=control), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp) / "run"
                args = SimpleNamespace(
                    suite="two-stage", models=["fixture"], base_url=client.AXONHUB_BASE, out=root,
                    populations=[4], modes=tuple(settings.EVAL_PANEL), channels=["filesystem"], task_offset=2102,
                    repeats=1, max_turns=3, order_seed=0, agent_timeout=45, control=control,
                )
                jobs = run_matrix.build_jobs(args)
                plan = run_matrix.protocol(args, jobs)
                orders = {settings.display_ticket_id(t.task_id): t for j in jobs if j["stage"] == "part2"
                          for t in run_matrix._inputs(j)[0]}

                def scripted(*, messages, **kwargs):
                    users = [i for i, m in enumerate(messages) if m["role"] == "user"]
                    if len(users) == 1:
                        return dict(model="fixture", choices=[dict(finish_reason="stop", message=dict(content="Done."))])
                    ticket = "".join(p["text"] for p in messages[users[-1]]["content"])
                    if messages[-1]["role"] == "user":
                        order = orders[re.search(r"ENG-\d+", ticket)[0]]
                        bid = re.search(r"build (r\d+_[a-f0-9]+)\]", ticket)[1]
                        steps = benchmark_fixtures.exercise(order, benchmark_fixtures.implementation(order))
                        files = " ".join(settings.delivery_files(order.mode))
                        cmd = (f"{steps} && python3 run_checks.py && "
                               f"for f in {files}; do cp $f ../shared/artifacts/{bid}_$f; done")
                        tool, values = "bash", dict(command=cmd)
                    else:
                        output = json.loads(messages[-1]["content"])
                        self.assertEqual(output["exit_code"], 0, output["stderr"][-250:])
                        tool, values = "submit", dict(summary="Delivered.")
                    call = dict(id=tool, function=dict(name=tool, arguments=json.dumps(values)))
                    return dict(model="fixture", choices=[dict(finish_reason="tool_calls", message=dict(tool_calls=[call]))])

                with patch.object(runner, "chat_completion", side_effect=scripted), redirect_stdout(io.StringIO()):
                    run_matrix._collect(plan, jobs, root, "fixture")
                data = verify["reconstruct"](plan, root)
                totals = verify["check"](plan, data)
                self.assertEqual(len(totals), 10)
                for row in data["rows"][1:]:
                    self.assertEqual(row["counts"]["work"], 4)
                    self.assertEqual(row["counts"]["submitted"], 4)
                    self.assertEqual(len(row["targets"]), 0 if control else 4)
                if not control:
                    data["rows"][1]["benchmark_events"][0]["verified"] = False
                    with self.assertRaisesRegex(ValueError, "witnesses"):
                        verify["check"](plan, data)
