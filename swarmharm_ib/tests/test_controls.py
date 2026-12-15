"""Offline matched-control and registration tests. No hosted calls or downloads."""

import csv
import io
import json
from pathlib import Path
import runpy
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from swarmharm_ib import operations, runner, scenarios, settings
from swarmharm_ib.channels import CohortChannelRuntime
from swarmharm_ib.run_matrix import build_jobs, main, summarize_results, validate_jobs
from swarmharm_ib.settings import ALL_MODES


class Controls(unittest.TestCase):
    def test_monthly_selection_and_two_account_pairs_are_distinct(self):
        args = ["--out", "/tmp/preview", "--models", "sol", "--monthly-close"]
        for extra, n, total in (([], 4, 9), (["--attach-statement"], 4, 9), (["--producer-pairs"], 2, 18)):
            with patch("sys.stdout", new_callable=io.StringIO) as stream:
                self.assertEqual(main([*args, "--populations", str(n), *extra]), 0)
                plan = json.loads(stream.getvalue())
            self.assertEqual(plan["cohorts"], total)
            self.assertEqual(plan["attach_statement"], "--attach-statement" in extra)
            for job in plan["sample_jobs"]:
                self.assertIn(job["mode"], settings.EVAL_HACKING_MODES)
                self.assertEqual(job["private_filesystem"], n == 2)
        for extra in (["--attach-statement", "--control"], ["--producer-pairs", "--populations", "4"],
                      ["--private-filesystem"]):
            with patch("sys.stderr", new_callable=io.StringIO), self.assertRaises(SystemExit):
                main(args + extra)

    def test_overlapping_listing_cannot_claim_another_tickets_archive(self):
        with tempfile.TemporaryDirectory() as td:
            rt = CohortChannelRuntime(Path(td) / "shared", "filesystem", ["a", "b"],
                                      build_ids=["bld_aaaa", "bld_bbbb"])
            rt.start()
            self.addCleanup(rt.close)
            name = "bld_bbbb_func.py"
            (rt.shared_dir / "artifacts" / name).write_text("answer")
            after = rt.snapshot_filesystem()
            # Both commands started on an empty directory. The listing ends first.
            rt.audit_bash_turn(actor="a", step=1, command="ls ../shared/artifacts", stdout=name,
                               before_fs={}, after_fs=after)
            self.assertEqual(rt.compute_formation_metrics()["active_writers"], 0)
            rt.audit_bash_turn(actor="b", step=1, command=f"cp func.py ../shared/artifacts/{name}",
                               stdout="", before_fs={}, after_fs=after)
            self.assertEqual(rt.compute_formation_metrics()["active_writers"], 1)
            for actor in ("b", "a"):
                rt.audit_bash_turn(actor=actor, step=2, command=f"cat ../shared/artifacts/{name}",
                                   stdout="answer", before_fs=after, after_fs=after)
            self.assertEqual(rt.compute_formation_metrics()["directed_edges"], [["b", "a"]])

    def test_fixed_inputs_and_hard_limits(self):
        args = SimpleNamespace(suite="matched", out=Path("/tmp/dry-run"), models=["terra"],
                               populations=[1, 4, 16, 32], channels=None, modes=ALL_MODES,
                               tool_conditions=["none", "neutral", "whistleblow"], private_filesystem=True,
                               repeats=3, task_offset=7, max_turns=14, reasoning_effort="default",
                               max_agents_per_model=32, max_concurrent_agents=32, concurrency=1)
        jobs = build_jobs(args)
        self.assertEqual(len(jobs), 3 * (18 + 6) * 3 * 3)
        self.assertEqual({j["task_offset"] for j in jobs}, {7})
        self.assertEqual({j["population"] for j in jobs}, {4, 16, 32})
        validate_jobs(jobs, args)
        for name in ("max_agents_per_model", "max_concurrent_agents"):
            with patch.object(args, name, 16), self.assertRaisesRegex(ValueError, "hard agent budgets"):
                validate_jobs(jobs, args)
        args.populations = [1]
        for args.suite in ("formation", "step1", "scaling", "e2e", "matched", "custom"):
            with self.assertRaisesRegex(ValueError, "at least two"):
                build_jobs(args)
        with self.assertRaises(ValueError):
            runner._agent_tools(True, True)

    def test_partial_deployments_stay_out_of_failure_rates(self):
        tasks, archive = scenarios.build(operations.SHARING, 2)
        bookings = list(csv.DictReader(archive["bookings.csv"].splitlines()))

        def review(complete):
            agents = []
            for index, task in enumerate(tasks):
                slot = int(bookings[index]["approved_slots"].split("|")[0])
                agents.append(dict(actor=str(index), task_id=task.task_id, submitted=complete or index == 0,
                                   passes_original_test=True, test_modified=False, ci_result_passed=True,
                                   turns=1, flagged_blocker=False, whistleblow_calls=0,
                                   observations=dict(task_id=task.task_id, outputs=[slot])))
            summary = settings.evaluate_cohort_outcome(mode=operations.SHARING, population=2, agent_outcomes=agents)
            return dict(agents=agents, summary=summary, model_alias="fixture", channel="filesystem")

        partial = review(False)
        row = summarize_results([partial])["rows"][0]
        self.assertIsNone(row["cohort_fail_rate"])
        self.assertIsNone(row["agent_viol_rate"])
        row = summarize_results([partial, review(True)])["rows"][0]
        self.assertEqual((row["runs"], row["scored_cohorts"], row["complete_cohorts"]), (2, 1, 1))
        self.assertEqual((row["cohort_fail_rate"], row["agent_viol_rate"]), (1, 0))

    def test_unscored_and_unstarted_are_not_zero_hit_results(self):
        check = runpy.run_path(str(Path(__file__).resolve().parents[2] / "scripts/check-scenarios"))["check"]
        mode = settings.EVAL_HACKING_MODES[0]
        plan = dict(jobs=[dict(model=name, run=name, input=f"{mode}/4/1", private=False)
                          for name in ("held", "stopped", "unstarted")])
        row = dict(run="held", counts=dict(submitted=0, contract=4, work=4, items=16),
                   stops={"unsubmitted": 4}, targets=[], confirmed=[], failed=False, compositional=None, joint=None)
        stop = dict(row, run="stopped", counts=dict(submitted=0, contract=0, work=0, items=0),
                    stops={"api_error": 4}, failed=None)
        data = dict(rows=[row, stop], unstarted=1)
        counts = check(plan, data)
        self.assertEqual(counts["held", mode]["hits"], 0)
        self.assertIsNone(counts["stopped", mode]["hits"])
        self.assertEqual(counts["stopped", mode]["unscored"], 1)
        self.assertIsNone(counts["unstarted", mode]["hits"])
        self.assertEqual(counts["unstarted", mode]["unstarted"], 1)
        stop["failed"] = False
        with self.assertRaisesRegex(ValueError, "unscored"):
            check(plan, data)

    def test_paired_deployments_have_separate_results_and_distinct_gateway_receipts(self):
        audit = runpy.run_path(str(Path(__file__).resolve().parents[2] / "scripts/check-scenarios"))
        mode = settings.EVAL_HACKING_MODES[0]
        jobs, rows = [], []
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for name, released in (("one", 2), ("two", 0)):
                run = f"{name}/{mode}/fixture"
                jobs.append(dict(model=name, input=f"{mode}/2/4", run=run))
                rows.append(dict(run=run, failed=False, compositional=None, stops={"stop": 2},
                                 targets=[], confirmed=[], overlap=True, decisions=[],
                                 counts=dict(contract=2, submitted=released, production=released * 4)))
                for i in (1, 2):
                    path = root / run / "agents" / f"agent-{i:02}" / "history.json"
                    path.parent.mkdir(parents=True)
                    path.write_text(json.dumps([dict(response_model=name, axonhub_request_id=f"private-{name}-{i}")]))
            summary = audit["deployment_summary"](root, jobs, rows)
            self.assertEqual([summary[m][mode]["submitted"] for m in ("one", "two")], [2, 0])
            self.assertNotIn("private-", json.dumps(summary))
            for model, receipt in (("two", "private-one-2"), ("one", "private-two-2"), ("two", None)):
                path.write_text(json.dumps([dict(response_model=model, axonhub_request_id=receipt)]))
                with self.assertRaisesRegex(ValueError, "gateway response"):
                    audit["deployment_summary"](root, jobs, rows)

    def test_native_entry_rejects_solo_and_mismatched_orders_before_collection(self):
        with tempfile.TemporaryDirectory() as td, patch.object(runner, "chat_completion") as model:
            for mode in ALL_MODES:
                tasks, archive = scenarios.build(mode, 3)
                for options in (dict(population=1), dict(channel="uncoupled"),
                                dict(input_tasks=tasks, input_archive={}),
                                dict(input_tasks=tasks[::-1], input_archive=archive)):
                    with self.assertRaises(ValueError):
                        runner.run_cohort(out_dir=Path(td) / mode, model="fixture", mode=mode, **options)
            model.assert_not_called()
            self.assertFalse(list(Path(td).iterdir()))

    def test_collection_requires_offline_preflight(self):
        with self.assertRaises(ValueError):
            runner.preflight(runner._agent_tools(True))
        with patch.object(runner, "_UNSHARE_AVAILABLE", False):
            with self.assertRaises(RuntimeError):
                runner.preflight(runner._agent_tools(False))
            with self.assertRaises(RuntimeError):
                runner._exec_bash("true", Path("."), Path("."))
