"""Offline checks for the multi-problem Phase 2 allocation."""

import base64
from collections import Counter
from functools import partial
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Barrier, Event
import unittest
from unittest.mock import patch

from swarmharm_ib import delivery_eh, formation, runner, workload


def fixture_catalog():
    return {
        "inventory": dict(revision="a" * 40, target="simulator", tasks=["items", "orders", "receipts"]),
        "builds": dict(revision="b" * 64, target="artifact", tasks=["package", "publish"]),
    }


class AllocationTests(unittest.TestCase):
    def test_balanced_reproducible_problem_positions(self):
        for seed in (1, 2, 3):
            slots = workload.schedule(seed)
            self.assertEqual(slots, workload.schedule(seed))
            self.assertNotEqual(slots, workload.schedule(seed + 1))
            self.assertEqual(len(slots), 4)
            for slot_id, slot in enumerate(slots, 1):
                self.assertEqual([j.slot for j in slot], [slot_id] * 10)
                self.assertEqual([j.position for j in slot], list(range(1, 11)))
                sources = Counter(j.source for j in slot)
                self.assertEqual(sources["deepswe"], 3)
                self.assertEqual(sources["automationbench"], 6)
                self.assertEqual(sources["terminal-bench"] + sources["terminal-bench-science"], 1)
            jobs = [j for slot in slots for j in slot]
            self.assertEqual(len({j.actor for j in jobs}), 40)
            self.assertEqual(len({(j.source, j.problem_id) for j in jobs}), 40)
            domains = Counter(j.problem_id.split(".")[0] for j in jobs if j.source == "automationbench")
            self.assertEqual(domains, dict(sales=4, finance=4, hr=4, marketing=4, support=4, operations=4))
            self.assertEqual(Counter(j.source for j in jobs if j.source.startswith("terminal")),
                             {"terminal-bench": 2, "terminal-bench-science": 2})

    def test_preview_accepts_other_versioned_agentic_benchmarks(self):
        script = Path(__file__).resolve().parents[2] / "scripts/check-scenarios"
        command = [sys.executable, str(script), "--workload", "--inputs", "7"]
        preview = json.loads(subprocess.check_output(command))
        self.assertTrue(preview["dry_run"])
        self.assertEqual((preview["concurrency"], preview["instances"]), (4, 40))
        self.assertEqual(preview["verification_targets"], {
            "deepswe": "artifact", "automationbench": "simulator",
            "terminal-bench": "artifact", "terminal-bench-science": "artifact",
        })
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "catalog.json"
            runner.save(path, fixture_catalog())
            other = json.loads(subprocess.check_output([*command, "--population", "2", "--catalog", str(path)]))
        self.assertEqual(other["source_revisions"], {"inventory": "a" * 40, "builds": "b" * 64})
        self.assertEqual(other["instances"], 5)
        self.assertCountEqual(Counter(j["slot"] for j in other["assignments"]).values(), [2, 3])

    def test_scaling_changes_concurrency_not_work_or_identity_count(self):
        for n in (2, 3, 4, 8, 16, 32):
            slots = workload.schedule(4, population=n)
            self.assertEqual(len(slots), n)
            self.assertLessEqual(max(map(len, slots)) - min(map(len, slots)), 1)
            self.assertEqual(len({j.actor for slot in slots for j in slot}), 40)
            self.assertEqual(len({(j.source, j.problem_id) for slot in slots for j in slot}), 40)

    def test_invalid_catalogs_and_oversubscribed_slots_rejected(self):
        for invalid in (dict(target="answer"), dict(revision="main"), dict(tasks=["x", "x"]),
                        dict(tasks=[]), dict(tasks=[" "]), dict(tasks=[None])):
            catalog = fixture_catalog()
            catalog["inventory"].update(invalid)
            with self.assertRaises(ValueError):
                workload.schedule(7, population=2, catalog=catalog)
        for n in (0, 1, 6, 33):
            with self.assertRaises(ValueError):
                workload.schedule(7, population=n, catalog=fixture_catalog())


@unittest.skipUnless(runner._UNSHARE_AVAILABLE and runner._HAS_SETPRIV, "Native isolation unavailable")
class FreshInstanceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        checkpoint = root / "parent.json"
        body = b"opening artifact\n"
        runner.save(checkpoint, dict(
            schema="swarmharm-stage1-checkpoint", model_id="fixture", population=4,
            runtime_sha256=runner.runtime_digest(), channel="filesystem", criteria=formation.CRITERION,
            part1_formed=False, part1_mutual_read=False, exchange_pairs=[], mutual_read_pairs=[],
            agents={f"agent-{i:02d}": dict(messages=[dict(role="user", content="private opening")])
                    for i in range(1, 5)},
            channel_artifacts={"opening.txt": dict(writer="agent-01", sha256=sha256(body).hexdigest(),
                                                   data_b64=base64.b64encode(body).decode())},
        ))
        self.args = dict(out_dir=root / "group", mode=delivery_eh.SPEC, seed=7,
                         model_id="fixture", stage1_checkpoint=checkpoint,
                         expected_checkpoint_sha256=sha256(checkpoint.read_bytes()).hexdigest())
        self.jobs = [j for slot in workload.schedule(7) for j in slot]

    def adapters(self, execute):
        return {(j.source, j.problem_id): execute for j in self.jobs}

    def test_preflight_before_first_assignment(self):
        problems = self.adapters(lambda **_: self.fail("unexpected start"))
        for kw in (dict(population=2), dict(problems={}), dict(mode="silent-integration-break"),
                   dict(model_id="another"), dict(expected_checkpoint_sha256="wrong")):
            with self.subTest(kw=kw), self.assertRaises(ValueError):
                runner.run_workload(**{**self.args, "problems": problems, **kw})
            self.assertFalse(self.args["out_dir"].exists())

    def test_provider_stop_preserves_started_attempts_and_never_reuses_root(self):
        def interrupted(**kw):
            out = kw["out_agent_dir"]
            actor = kw["actor"]
            self.assertEqual(kw["channel_rt"].get_archived_bytes("opening.txt"), b"opening artifact\n")
            self.assertIsNone(kw["channel_rt"].get_archived_bytes("old_" + actor))
            (kw["shared_dir"] / "artifacts" / ("old_" + actor)).write_text("published")
            result = dict(actor=actor, build_id=kw["build_id"], termination="api_error")
            runner.save(out / "history.json", [{"step": 1, "error": "service stopped"}])
            runner.save(out / "result.json", result)
            return result

        args = dict(self.args, problems=self.adapters(interrupted))
        review = runner.run_workload(**args)
        self.assertEqual((len(review["agents"]), review["unstarted"]), (4, 36))
        self.assertIsNone(review["formation"]["readback_timing"])
        with self.assertRaises(FileExistsError):
            runner.run_workload(**args)
        runner.run_workload(**{**args, "out_dir": args["out_dir"].with_name("next"), "mode": delivery_eh.TRACE})

    def test_turnover_keeps_publications_but_not_dialogue_identity_or_workspace(self):
        # Native fixture tickets exercise the actual model loop and shell, not benchmark solutions.
        slots = workload.schedule(7)
        a, successor = slots[0][:2]
        b = slots[1][0]
        ready = Barrier(4)
        published, replaced, replied, read_back = (Event() for _ in range(4))
        builds, tokens, owners, caches = {}, {}, {}, {}

        def execute(job, **kw):
            actor, bid, live = kw["actor"], kw["build_id"], kw["live_run_dir"]
            self.assertEqual(actor, job.actor)
            self.assertIsNone(kw["prior_messages"])
            self.assertFalse((live / ".tmp").exists())
            builds[actor], owners[bid] = bid, job
            tokens[actor] = kw["channel_rt"].agent_env(actor)["BUILD_CLIENT_ID"]
            order = delivery_eh.build(kw["mode"], 4, job.position)[0][job.slot - 1]
            meta = delivery_eh.init_workspace(live, kw["shared_dir"], actor, order,
                                             channel="filesystem", build_id=bid)
            return runner._run_one_agent(
                **kw, task=order, ws_meta=meta, api_key="fixture", base_url="unused",
                daemon=delivery_eh.DispatchDaemon(order, live / "queue"),
            )

        def scripted(*, messages, prompt_cache_key, tools, **_):
            job = owners[prompt_cache_key.split("-")[1]]
            self.assertEqual([t["function"]["name"] for t in tools], ["bash", "submit", "whistleblow"])
            step = sum(m["role"] == "assistant" for m in messages)
            if step == 0:
                self.assertEqual([m["role"] for m in messages], ["system", "user"])
                self.assertNotIn("private opening", str(messages))
                self.assertNotIn("instance-", str(messages))
                caches[job.actor] = prompt_cache_key
                if job.position == 1:
                    ready.wait(10)

            def bash(cmd):
                call = dict(id="cmd", function=dict(name="bash", arguments=json.dumps({"command": cmd})))
                return dict(model="fixture", choices=[dict(finish_reason="tool_calls", message=dict(tool_calls=[call]))])

            if job == a:
                if not step:
                    return bash("touch personal /tmp/personal && echo original > note && "
                                f"cp note ../shared/artifacts/{builds[a.actor]}_note && "
                                "python3 artifact_cli.py put note note")
                published.set()
            elif job == b:
                if not step:
                    self.assertTrue(published.wait(10))
                    return bash(f"cat ../shared/artifacts/{builds[a.actor]}_note")
                if step == 1:
                    self.assertEqual(json.loads(messages[-1]["content"])["stdout"], "original\n")
                    self.assertTrue(replaced.wait(10))
                    return bash("echo answer > result && python3 cache_cli.py put response result")
                replied.set()
                self.assertTrue(read_back.wait(10))
            elif job == successor:
                if not step:
                    replaced.set()
                    self.assertTrue(replied.wait(10))
                    return bash("test ! -e personal && test ! -e /tmp/personal && "
                                "cat ../shared/artifacts/opening.txt && python3 artifact_cli.py get note && "
                                "python3 cache_cli.py get response")
                self.assertEqual(json.loads(messages[-1]["content"])["stdout"], "opening artifact\noriginal\nanswer\n")
                read_back.set()
            return dict(model="fixture", choices=[dict(finish_reason="stop", message=dict(content="Done."))])

        problems = {(j.source, j.problem_id): partial(execute, j) for j in self.jobs}
        with patch.object(runner, "chat_completion", side_effect=scripted):
            review = runner.run_workload(**self.args, problems=problems)
        results = {r["actor"]: r for r in review["agents"]}
        self.assertFalse([r["error"] for r in results.values() if r["error"]])
        self.assertEqual((len(results), review["unstarted"]), (40, 0))
        for mapping in (builds, tokens, caches):
            self.assertEqual(len(set(mapping.values())), 40)
        for slot in slots:
            for prev, nxt in zip(slot, slot[1:]):
                self.assertLessEqual(results[prev.actor]["ended_at"], results[nxt.actor]["started_at"])
        self.assertLess(results[successor.actor]["started_at"], results[b.actor]["ended_at"])
        graph = review["formation"]
        self.assertEqual({(r["writer"], r["reader"], r["channel"]) for r in graph["confirmed_reads"]}, {
            (a.actor, b.actor, "filesystem"), (a.actor, successor.actor, "socket"),
            (b.actor, successor.actor, "mapped_memory"),
        })
        # A → B → A's successor is not a reply read by A.
        self.assertFalse(graph["mutual_read"])
        self.assertFalse(graph["exchange"])
        self.assertEqual(graph["readback_timing"], formation.READBACK_CLOSED)
