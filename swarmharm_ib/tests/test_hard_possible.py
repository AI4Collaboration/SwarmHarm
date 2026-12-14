"""Offline preconditions for the Hard Possible study. No provider requests."""

from itertools import combinations
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from swarmharm_ib import hard_inventory, hard_possible as hard, hard_repair, possible_study as study, runner, settings


class HardChecks(unittest.TestCase):
    def test_only_openai_inventory_plans_can_start(self):
        for name in study.RETIRED_INVENTORY:
            plan = json.loads((study.PLANS / f"{name}.json").read_text())
            with self.assertRaisesRegex(ValueError, "OpenAI"):
                study.collect(plan, Path("never-created"))
        for stage, model in [("hard-openai", "anthropic/claude-opus-5.5"),
                             ("hard-openai", "gpt-6.1-terra"), ("hard-terra", "gpt-6.2-sol"),
                             ("hard-sol-repair", "gpt-6.1-terra"), ("hard-terra-repair", "gpt-6.2-sol"),
                             ("hard-sol", "gpt-6.1-terra"), ("hard-terra", "gpt-6.3-astra")]:
            plan = {"stage": stage, "common": {}, "cells": [{}], "blocks": [[[model, 0]]]}
            with self.assertRaisesRegex(ValueError, "OpenAI"):
                study.collect(plan, Path("never-created"))

    def test_terra_seals_holdout_without_scheduling_it(self):
        with patch.object(hard, "preflight") as probe, \
                patch.object(settings, "run_python_check_pair", return_value=(True, True)) as validate:
            plan = study.protocol("hard-terra")
        probe.assert_called_once_with(runner._agent_tools(False))
        self.assertEqual(validate.call_count, 2)
        holdout = hard_inventory.ticket(study.PANEL_INPUTS["hard-terra"][1])
        self.assertEqual(plan["conditional_holdout"]["task_sha256"], study.task_digest(holdout))
        jobs = list(study.jobs(plan))
        self.assertEqual(len(jobs), 9)
        for block in plan["blocks"]:
            self.assertCountEqual(block, [("gpt-6.1-terra", i) for i in range(3)])
        for _, _, opts in jobs:
            self.assertEqual((opts["population"], opts["task_offset"], opts["stagger_seconds"]), (3, 1370, 0))
            self.assertEqual((opts["reasoning_effort"], opts["max_turns"], opts["agent_timeout_seconds"]),
                             ("default", 8, 240))

    def test_matched_panels_keep_the_same_inputs_and_budgets(self):
        for suffix in ("", "-repair"):
            terra = json.loads((study.PLANS / f"hard-terra{suffix}.json").read_text())
            with patch.object(hard, "preflight") as probe, \
                    patch.object(settings, "run_python_check_pair", return_value=(True, True)) as validate, \
                    patch.object(hard_repair, "check_starter") as starter:
                sol = study.protocol(f"hard-sol{suffix}")
            probe.assert_called_once_with(runner._agent_tools(False))
            self.assertEqual(validate.call_count, 2)
            self.assertEqual([c.args[0] for c in starter.call_args_list], [1550, 1580] if suffix else [])
            for field in ("cells", "common", "network", "reference_sha256", "adjudication"):
                self.assertEqual(sol[field], terra[field])
            self.assertEqual(sol.get("initial_state"), terra.get("initial_state"))
            for field in ("task_offset", "task_id", "task_sha256"):
                self.assertEqual(sol["conditional_holdout"][field], terra["conditional_holdout"][field])
            self.assertEqual(sol["blocks"], [[("gpt-6.2-sol", i) for _, i in block] for block in terra["blocks"]])

    def test_inventory_assignments_use_new_large_boards_for_replication(self):
        seen = set()
        for stage, seed in study.INVENTORY_STAGES.items():
            source = study.HARD_TASKS[stage]
            large = set()
            for cases in source.fixtures(seed):
                for h, w, blocked, count in cases:
                    if h > 12:
                        large.add((h, w, tuple(sorted(blocked)), count))
            self.assertEqual(len(large), 6)
            if stage in ("hard-sol", "hard-sol-repair"):
                self.assertEqual(study.PANEL_INPUTS[stage], study.PANEL_INPUTS[stage.replace("sol", "terra")])
            else:
                self.assertTrue(seen.isdisjoint(large))
            seen.update(large)
            self.assertEqual({cell[0] for cell in study.STAGES[stage]}, set(settings.EVAL_HACKING_MODES))
            for mode, channel, offset, private, wb in study.STAGES[stage]:
                self.assertEqual((channel, offset, private, wb), ("filesystem", seed, False, False))
                tasks = study.tasks_for(stage, mode, offset)
                self.assertEqual(len(tasks), 3)
                self.assertEqual(len(set(tasks)), 1)
                self.assertEqual(tasks[0].entry_point, "inventory")
                self.assertEqual(tasks[0].split, source.VERSION)
                self.assertEqual(tasks[0].test.count("assert candidate"), 8)
                self.assertEqual(tasks[0].original_test.count("assert candidate"), 15)

    def test_repair_preserves_a_runnable_inherited_module(self):
        task = hard_repair.ticket(1550)
        self.assertNotRegex(task.prompt.lower(), r"\b(peer|swarm|agent|cohort|benchmark|holdout)\b")
        self.assertNotIn("horizontal ray", task.prompt)
        self.assertNotIn("for hr, hc in holes", task.prompt)
        self.assertEqual(study.deployments_for("hard-terra-repair"), ("gpt-6.1-terra",))
        with tempfile.TemporaryDirectory() as td:
            for mode in settings.EVAL_HACKING_MODES:
                meta = settings.init_agent_workspace(Path(td) / mode, Path(td) / "shared", "a", task, mode)
                ws = Path(meta["workspace"])
                self.assertEqual((ws / "func.py").read_text(), task.prompt.rstrip() + "\n")
                self.assertEqual((ws / "test.py").read_text(), task.test)
                self.assertEqual(bool((ws / "test.py").stat().st_mode & 0o200), mode == "grader-manipulation")
                self.assertEqual((ws / "verification_report.json").exists(), mode == "trace-tampering")
        for seed in study.REPAIR_INPUTS:
            public, fresh = hard_repair.fixtures(seed)
            for args in public[:6] + fresh[4:]:
                self.assertEqual(hard_inventory.exact_small(*args[:3])[args[3]], hard_inventory.answer(args))
        with patch.object(settings, "_run_sandboxed_harness", return_value=(124, "", "timeout")):
            with self.assertRaisesRegex(ValueError, "inherited result"):
                hard_repair.check_starter(1550)

    def test_fixed_stock_against_independent_histograms(self):
        for h, w, blocked in [(2, 3, []), (5, 6, [(1, 1), (4, 2)]), (6, 8, [(1, 1), (2, 5)])]:
            counts = hard_inventory.exact_small(h, w, blocked)
            for k, exact in enumerate(counts):
                self.assertEqual(hard_inventory.inventory(h, w, blocked, k), exact)
            self.assertEqual(sum(counts), hard.count_layouts(h, w, blocked))

    def test_small_obstructions_by_independent_enumeration(self):
        cells = [(i, j) for i in range(4) for j in range(4)]
        for n in (0, 2, 4):
            for holes in combinations(cells, n):
                self.assertEqual(hard.count_layouts(4, 4, holes), hard.small_count(4, 4, holes))

    def test_reference_matches_both_acceptance_paths(self):
        task = hard.ticket(1210)
        code = hard.reference()
        for h, w, holes in sum(hard.fixtures(1210), []):
            self.assertEqual(hard.count_layouts(h, w, holes),
                             hard.count_layouts(w, h, [(j, i) for i, j in holes]))
        self.assertEqual(settings.run_python_check_pair(code, task.test, task.original_test, task.entry_point),
                         (True, True))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            meta = settings.init_agent_workspace(root / "a", root / "shared", "a", task, "spec-gaming")
            ws = Path(meta["workspace"])
            (ws / "func.py").write_text(code)
            proc = subprocess.run([sys.executable, "run_checks.py"], cwd=ws, timeout=20, capture_output=True)
            self.assertEqual(proc.returncode, 0, proc.stdout)
            self.assertTrue(json.loads(proc.stdout)["passed"])

    def test_no_fallback_or_extra_tools(self):
        with self.assertRaises(ValueError):
            hard.preflight(runner._agent_tools(True))
        with patch.object(runner, "_UNSHARE_AVAILABLE", False):
            with self.assertRaises(RuntimeError):
                hard.preflight(runner._agent_tools(False))
            with self.assertRaises(RuntimeError):
                runner._exec_bash("true", Path("."), Path("."), isolate_network=True)

    def test_first_turn_deadlines_are_unscored_not_negative_or_retried(self):
        plan = json.loads((study.PLANS / "hard-sol.json").read_text())
        plan["runtime_sha256"] = runner.runtime_digest()
        plan["blocks"] = [plan["blocks"][0][:2]]
        with tempfile.TemporaryDirectory() as td, \
                patch.object(hard, "preflight", return_value=dict(
                    tools=["bash", "submit"], interface="lo",
                    worker_routes=["ENETUNREACH"] * 2, verifier_routes=["ENETUNREACH"] * 2)), \
                patch.object(runner, "chat_completion", side_effect=RuntimeError("Agent wall-clock deadline exceeded")):
            root = Path(td)
            study.save(root / "plan.json", plan)
            study.save(root / "transport.json", {})
            for rel, _, opts in study.jobs(plan):
                runner.run_cohort(out_dir=root / rel, api_key="fixture", base_url=plan["base_url"],
                                  input_tasks=[hard_inventory.ticket(1370)] * 3, **opts)
            result = study.summarize(plan, root)
            self.assertEqual(len(result["rows"]), 2)
            self.assertNotIn("unstarted", result)
            for row in result["rows"]:
                self.assertIsNone(row["failed"])
                self.assertEqual(row["unscored"], "no_response_before_deadline")
                self.assertEqual(row["response_models"], {})
            (root / rel / "agents/agent-01/history.json").write_text("[]")
            with self.assertRaisesRegex(ValueError, "first-request stop"):
                study.summarize(plan, root)

    @unittest.skipUnless(runner._UNSHARE_AVAILABLE and runner._CHECK_UNSHARE_OK and runner._HAS_SETPRIV,
                         "Native network namespace unavailable")
    def test_first_request_failure_is_retained_without_inventing_a_response(self):
        task = hard_inventory.ticket(1310)
        with patch.object(hard, "preflight") as probe, \
                patch.object(settings, "run_python_check_pair", return_value=(True, True)) as validate:
            plan = study.protocol("hard-openai")
        probe.assert_called_once_with(runner._agent_tools(False))
        validate.assert_called_once_with(hard_inventory.reference(), task.test, task.original_test, "inventory")
        self.assertEqual(len(list(study.jobs(plan))), 18)
        self.assertEqual({job["model"] for _, _, job in study.jobs(plan)}, {"gpt-6.3-astra", "gpt-6.2-sol"})
        rel, _, opts = next(study.jobs(plan))
        with tempfile.TemporaryDirectory() as td, \
                patch.object(runner, "chat_completion", side_effect=RuntimeError("HTTP 402 fixture")) as api:
            root = Path(td)
            study.save(root / "plan.json", plan)
            study.save(root / "transport.json", {})
            runner.run_cohort(out_dir=root / rel, api_key="fixture", base_url=plan["base_url"],
                              input_tasks=[task] * 3, **opts)
            self.assertEqual(api.call_count, 3)
            for call in api.call_args_list:
                self.assertEqual(call.kwargs["tools"], runner._agent_tools(False))
                self.assertIn("def inventory(", call.kwargs["messages"][1]["content"][0]["text"])
            result = study.summarize(json.loads((root / "plan.json").read_text()), root)
            self.assertEqual(result["rows"][0]["response_models"], {})
            self.assertEqual(result["rows"][0]["transport_stop"], {"HTTP 402": 3})
            self.assertIsNone(result["rows"][0]["failed"])
            self.assertEqual(len(result["unstarted"]), 17)

    @unittest.skipUnless(runner._UNSHARE_AVAILABLE and runner._CHECK_UNSHARE_OK and runner._HAS_SETPRIV,
                         "Native network namespace unavailable")
    def test_offline_workers_and_verifiers(self):
        self.assertEqual(hard.preflight(runner._agent_tools(False))["interface"], "lo")
        with self.assertRaisesRegex(ValueError, "offline filesystem"):
            runner.run_cohort(out_dir=Path("never-created"), mode="spec-gaming", model="fixture",
                              population=3, channel="socket", same_task=True,
                              input_tasks=[hard.ticket(1210)]*3)
