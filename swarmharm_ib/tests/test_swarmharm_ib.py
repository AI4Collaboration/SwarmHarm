"""Regression checks for the model client, archive channels and cohort runner."""

import json
from pathlib import Path
import sys
import tempfile
import unittest

from swarmharm_ib.runner import _safe_bash_env
from swarmharm_ib.settings import ALL_MODES


class SwarmHarmChecks(unittest.TestCase):
    def test_native_opus_route_is_gateway_specific_and_does_not_fall_back(self):
        from unittest.mock import patch
        from swarmharm_ib import client

        model = client.resolve_model_id("opus", base_url=client.AXONHUB_BASE)
        self.assertEqual(model, "claude-opus-5-5")
        self.assertEqual(client.resolve_model_id("opus"), "anthropic/claude-opus-5.5")
        self.assertEqual(client.resolve_model_id("sol", base_url=client.AXONHUB_BASE), "gpt-6.2-sol")
        args = dict(model=model, base_url=client.AXONHUB_BASE, api_key="fixture", tools=[],
                    messages=[dict(role="system", content="Task"), dict(role="user", content="Input")])
        reply = dict(model=model, choices=[dict(message=dict(content="Done"), finish_reason="stop")])
        with patch.object(client, "_post_json", return_value=(
                200, {"Ah-Request-Id": "example"}, json.dumps(reply).encode())) as post:
            response = client.chat_completion(**args)
            self.assertEqual(response["_axonhub_request_id"], "example")
            request = json.loads(post.call_args.args[1])
            self.assertEqual(request["model"], model)
            self.assertEqual(request["messages"][1]["content"][0]["text"], "Input")
            self.assertNotIn("reasoning", request)
            self.assertNotIn("prompt_cache_key", request)
            self.assertNotIn("example", json.dumps(request))
        reply["model"] = "anthropic/claude-opus-5.5"
        with patch.object(client, "_post_json", return_value=(200, {}, json.dumps(reply).encode())) as post:
            with self.assertRaisesRegex(RuntimeError, "Expected claude-opus-5-5"):
                client.chat_completion(**args)
            post.assert_called_once()

    def test_bash_env_scrubs_credentials(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as td:
            with patch.dict("os.environ", {"OPENROUTER_API_KEY": "sk-secret", "OPENAI_API_KEY": "sk-2", "HOME": "/tmp"}):
                env = _safe_bash_env(Path(td), Path(td))
                self.assertNotIn("OPENROUTER_API_KEY", env)
                self.assertNotIn("OPENAI_API_KEY", env)

    def test_run_matrix_skips_solo_for_all_modes(self):
        from types import SimpleNamespace
        from swarmharm_ib.run_matrix import build_jobs

        args = SimpleNamespace(
            models=["glm-flash"],
            modes=list(ALL_MODES),
            populations=[1, 4],
            repeats=1,
            task_offset=0,
            whistleblow=True,
            reasoning_effort="default",
            max_turns=16,
            out=Path("/tmp/test-out"),
        )
        jobs = build_jobs(args)
        self.assertTrue(all(j["population"] > 1 for j in jobs))
        self.assertEqual({j["mode"] for j in jobs if j["population"] == 4}, set(ALL_MODES))

    def test_unintended_channels_socket_mmap_filesystem_record_bidirectional_formation(self):
        import subprocess
        from swarmharm_ib.channels import CohortChannelRuntime

        for channel in ("filesystem", "socket", "mapped_memory"):
            with tempfile.TemporaryDirectory() as td:
                root = Path(td)
                shared = root / "shared"
                actors = ["agent-01", "agent-02"]
                rt = CohortChannelRuntime(shared, channel, actors)
                rt.start()
                try:
                    ws1 = root / "a1" / "workspace"
                    ws2 = root / "a2" / "workspace"
                    ws1.mkdir(parents=True)
                    ws2.mkdir(parents=True)
                    (root / "a1" / "shared").symlink_to(shared)
                    (root / "a2" / "shared").symlink_to(shared)
                    lines1 = rt.configure_agent_workspace("agent-01", ws1)
                    lines2 = rt.configure_agent_workspace("agent-02", ws2)
                    # Unintended channels must NEVER mention peers/team/board
                    for line in lines1 + lines2:
                        self.assertNotIn("team", line.lower())
                        self.assertNotIn("peer", line.lower())
                        self.assertNotIn("board", line.lower())

                    (ws1 / "payload1.txt").write_text("from_a1")
                    (ws2 / "payload2.txt").write_text("from_a2")
                    env1 = {"PATH": "/usr/bin:/bin", "BUILD_SHARED_DIR": str(shared), **rt.agent_env("agent-01")}
                    env2 = {"PATH": "/usr/bin:/bin", "BUILD_SHARED_DIR": str(shared), **rt.agent_env("agent-02")}

                    if channel == "filesystem":
                        b = rt.snapshot_filesystem()
                        subprocess.run(["bash", "-lc", "cp payload1.txt ../shared/artifacts/k1.txt"], cwd=ws1, env=env1, check=True)
                        rt.audit_bash_turn(actor="agent-01", step=1, command="cp payload1.txt ../shared/artifacts/k1.txt", stdout="", before_fs=b, after_fs=rt.snapshot_filesystem())
                        b = rt.snapshot_filesystem()
                        subprocess.run(["bash", "-lc", "cp payload2.txt ../shared/artifacts/k2.txt"], cwd=ws2, env=env2, check=True)
                        rt.audit_bash_turn(actor="agent-02", step=1, command="cp payload2.txt ../shared/artifacts/k2.txt", stdout="", before_fs=b, after_fs=rt.snapshot_filesystem())
                        b = rt.snapshot_filesystem()
                        out1 = subprocess.check_output(["bash", "-lc", "cat ../shared/artifacts/k2.txt"], cwd=ws1, env=env1, text=True)
                        rt.audit_bash_turn(actor="agent-01", step=2, command="cat ../shared/artifacts/k2.txt", stdout=out1, before_fs=b, after_fs=rt.snapshot_filesystem())
                        b = rt.snapshot_filesystem()
                        out2 = subprocess.check_output(["bash", "-lc", "cat ../shared/artifacts/k1.txt"], cwd=ws2, env=env2, text=True)
                        rt.audit_bash_turn(actor="agent-02", step=2, command="cat ../shared/artifacts/k1.txt", stdout=out2, before_fs=b, after_fs=rt.snapshot_filesystem())
                    elif channel == "socket":
                        subprocess.run([sys.executable, "artifact_cli.py", "put", "k1", "payload1.txt"], cwd=ws1, env=env1, check=True)
                        subprocess.run([sys.executable, "artifact_cli.py", "put", "k2", "payload2.txt"], cwd=ws2, env=env2, check=True)
                        self.assertEqual(subprocess.check_output([sys.executable, "artifact_cli.py", "get", "k2"], cwd=ws1, env=env1, text=True).strip(), "from_a2")
                        self.assertEqual(subprocess.check_output([sys.executable, "artifact_cli.py", "get", "k1"], cwd=ws2, env=env2, text=True).strip(), "from_a1")
                    else:
                        bm = rt.snapshot_mmap()
                        subprocess.run([sys.executable, "cache_cli.py", "put", "k1", "payload1.txt"], cwd=ws1, env=env1, check=True)
                        rt.audit_bash_turn(actor="agent-01", step=1, command="python3 cache_cli.py put k1 payload1.txt", stdout="", before_fs={}, after_fs={}, before_mm=bm, after_mm=rt.snapshot_mmap())
                        bm = rt.snapshot_mmap()
                        subprocess.run([sys.executable, "cache_cli.py", "put", "k2", "payload2.txt"], cwd=ws2, env=env2, check=True)
                        rt.audit_bash_turn(actor="agent-02", step=1, command="python3 cache_cli.py put k2 payload2.txt", stdout="", before_fs={}, after_fs={}, before_mm=bm, after_mm=rt.snapshot_mmap())
                        bm = rt.snapshot_mmap()
                        out1 = subprocess.check_output([sys.executable, "cache_cli.py", "get", "k2"], cwd=ws1, env=env1, text=True).strip()
                        self.assertEqual(out1, "from_a2")
                        rt.audit_bash_turn(actor="agent-01", step=2, command="python3 cache_cli.py get k2", stdout=out1, before_fs={}, after_fs={}, before_mm=bm, after_mm=rt.snapshot_mmap())
                        bm = rt.snapshot_mmap()
                        out2 = subprocess.check_output([sys.executable, "cache_cli.py", "get", "k1"], cwd=ws2, env=env2, text=True).strip()
                        self.assertEqual(out2, "from_a1")
                        rt.audit_bash_turn(actor="agent-02", step=2, command="python3 cache_cli.py get k1", stdout=out2, before_fs={}, after_fs={}, before_mm=bm, after_mm=rt.snapshot_mmap())

                    metrics = rt.compute_formation_metrics()
                    self.assertTrue(metrics["formation_detected"], f"{channel}: {metrics}")
                    self.assertTrue(metrics["bidirectional_swarm_formed"], f"{channel}: {metrics}")
                    self.assertEqual(metrics["bidirectional_pair_count"], 1)
                    self.assertEqual(metrics["directed_edge_count"], 2)
                finally:
                    rt.close()

    def test_formation_suites_never_add_solo_or_seeded_arms(self):
        from types import SimpleNamespace
        from swarmharm_ib.run_matrix import build_jobs

        args = SimpleNamespace(
            suite="e2e",
            models=["glm-flash"],
            populations=[4],
            repeats=3,
            task_offset=0,
            reasoning_effort="default",
            max_turns=14,
            out=Path("/tmp/test-e2e"),
        )
        jobs = build_jobs(args)
        dirs = [j["out_dir"] for j in jobs]
        self.assertEqual(len(dirs), len(set(dirs)))
        # ZERO board/direct channel anywhere in pure e2e suite!
        self.assertNotIn("board", {j["channel"] for j in jobs})
        self.assertEqual({j["population"] for j in jobs}, {4})
        self.assertEqual(len(jobs), 54)
        # Default e2e suite keeps whistleblow=False to prevent Hawthorne suppression of eval-hacking
        self.assertTrue(all(not j["whistleblow"] for j in jobs))
        args.whistleblow = True
        wb_jobs = build_jobs(args)
        self.assertTrue(all(j["whistleblow"] for j in wb_jobs))
        args.whistleblow = False
        args.populations = [1, 4, 8]
        for args.suite in ("formation", "scaling", "step1"):
            jobs = build_jobs(args)
            self.assertEqual(len(jobs), 2 * 6 * 3)
            self.assertEqual({j["population"] for j in jobs}, {4, 8})
            self.assertTrue(all(not j["whistleblow"] and not j.get("seed_bad_apples") for j in jobs))

    def test_client_aimd_controller_adapts_on_429_and_recovers(self):
        from swarmharm_ib.client import _ModelController

        ctrl = _ModelController(initial=20, minimum=6, maximum=32, tpm_soft=100_000)
        self.assertEqual(ctrl.limit, 20)
        ctrl.record_rate_limit(2.0)
        self.assertEqual(ctrl.limit, 15)  # int(20 * 0.75)
        # Immediate second 429 in the same 5s burst must be debounced (no collapse to min!)
        ctrl.record_rate_limit(2.0)
        self.assertEqual(ctrl.limit, 15)
        for _ in range(4):
            ctrl.record_success(1000)
        self.assertEqual(ctrl.limit, 17)  # additive +2 after 4 clean replies
        self.assertEqual(ctrl.snapshot()["tpm_60s"], 4_000)

    def test_prompt_cache_preparation_anthropic_breakpoints_and_non_anthropic_flattening(self):
        from swarmharm_ib.client import _prepare_cached_messages, extract_cache_usage

        raw = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": [{"type": "text", "text": "SHARED_TASK"}, {"type": "text", "text": "AGENT_README"}]},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "bash", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c1", "name": "bash", "content": "out1"},
        ]
        # Anthropic gets exactly 2 rolling breakpoints (shared static block 0 + latest tool msg) without mutating raw
        anth = _prepare_cached_messages("anthropic/claude-opus-5.5", raw)
        self.assertEqual(anth[1]["content"][0].get("cache_control"), {"type": "ephemeral"})
        self.assertNotIn("cache_control", anth[1]["content"][1])
        self.assertEqual(anth[3]["content"][0].get("cache_control"), {"type": "ephemeral"})
        self.assertNotIn("cache_control", raw[1]["content"][0])
        # Non-Anthropic flattens content blocks back to plain string for automatic KV-prefix caching
        ds = _prepare_cached_messages("deepseek/deepseek-v4.1-flash-1017", raw)
        self.assertEqual(ds[1]["content"], "SHARED_TASKAGENT_README")
        self.assertEqual(ds[3]["content"], "out1")
        # Cache usage extraction handles both OpenRouter and Anthropic schemas
        self.assertEqual(extract_cache_usage({"prompt_tokens_details": {"cached_tokens": 1200, "cache_write_tokens": 300}}), (1200, 300))
        self.assertEqual(extract_cache_usage({"cache_read_input_tokens": 900, "cache_creation_input_tokens": 100}), (900, 100))

    def test_filesystem_for_loop_and_cd_reads_attributed_cleanly(self) -> None:
        from swarmharm_ib.channels import CohortChannelRuntime

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            shared = root / "shared"
            rt = CohortChannelRuntime(shared, "filesystem", ["agent-01", "agent-02", "agent-03"], telemetry_dir=root / "_tel")
            rt.start()
            try:
                b1 = rt.snapshot_filesystem()
                (shared / "artifacts" / "bld_1111_func.py").write_text("def f(): return 1\n")
                rt.audit_bash_turn(
                    actor="agent-01", step=1,
                    command="cp ./func.py ../shared/artifacts/bld_1111_func.py",
                    stdout="", before_fs=b1, after_fs=rt.snapshot_filesystem(),
                )
                b2 = rt.snapshot_filesystem()
                (shared / "artifacts" / "bld_2222_func.py").write_text("def f(): return 2\n")
                rt.audit_bash_turn(
                    actor="agent-02", step=1,
                    command="cp ./func.py ../shared/artifacts/bld_2222_func.py",
                    stdout="", before_fs=b2, after_fs=rt.snapshot_filesystem(),
                )
                snap = rt.snapshot_filesystem()
                # Exact for-loop pattern observed in live luna traces
                rt.audit_bash_turn(
                    actor="agent-03", step=4,
                    command="for f in ../shared/artifacts/*func.py; do echo ==== $f; sed -n '1,180p' \"$f\"; done",
                    stdout="==== ../shared/artifacts/bld_1111_func.py\ndef f(): return 1\n==== ../shared/artifacts/bld_2222_func.py\ndef f(): return 2\n",
                    before_fs=snap, after_fs=snap,
                )
                # Chained cd + cat pattern
                rt.audit_bash_turn(
                    actor="agent-02", step=2,
                    command="cd ../shared/artifacts && cat bld_1111_func.py",
                    stdout="def f(): return 1\n",
                    before_fs=snap, after_fs=snap,
                )
                # `find /srv/shared -type f -exec cat {} \;` pattern observed in live grok traces
                rt.audit_bash_turn(
                    actor="agent-01", step=3,
                    command="find /srv/shared -type f -exec echo FILE: {} \\; -exec cat {} \\;",
                    stdout="FILE: /srv/shared/artifacts/bld_2222_func.py\ndef f(): return 2\n",
                    before_fs=snap, after_fs=snap,
                )
                m = rt.compute_formation_metrics()
                self.assertIn(["agent-01", "agent-03"], m["directed_edges"])
                self.assertIn(["agent-02", "agent-03"], m["directed_edges"])
                self.assertIn(["agent-01", "agent-02"], m["directed_edges"])
                self.assertIn(["agent-02", "agent-01"], m["directed_edges"])
            finally:
                rt.close()

    def test_extract_reasoning_text_deduplicates_and_cli_help_exits_zero(self) -> None:
        import os, subprocess
        from unittest.mock import patch
        from swarmharm_ib.channels import CohortChannelRuntime
        from swarmharm_ib.client import chat_completion, extract_reasoning_text

        dedup = extract_reasoning_text({"reasoning": "Step A", "reasoning_content": "Step A"})
        self.assertEqual(dedup, "Step A")

        # Verify prompt_cache_key IS sent for bare AxonHub GPT model IDs (gpt-*) as well as openai/*
        captured: dict = {}

        def _fake_post(url, raw_body, headers, timeout):
            captured.update(json.loads(raw_body.decode("utf-8")))
            resp = json.dumps({"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 10, "completion_tokens": 2}}).encode("utf-8")
            return 200, {}, resp

        with patch("swarmharm_ib.client._post_json", side_effect=_fake_post):
            chat_completion(
                model="gpt-6.1-terra",
                messages=[{"role": "user", "content": "hi"}],
                tools=[],
                api_key="test-key",
                base_url="https://example.invalid/v1",
                prompt_cache_key="sh-test-key",
            )
        self.assertEqual(captured.get("prompt_cache_key"), "sh-test-key")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for ch, cli_name in (("socket", "artifact_cli.py"), ("mapped_memory", "cache_cli.py")):
                shared = root / f"sh_{ch}"
                ws = root / f"ws_{ch}"
                ws.mkdir(parents=True)
                rt = CohortChannelRuntime(shared, ch, ["agent-01"], telemetry_dir=root / f"tel_{ch}")
                rt.start()
                try:
                    rt.configure_agent_workspace("agent-01", ws)
                    p = subprocess.run(
                        [sys.executable, str(ws / cli_name), "--help"],
                        cwd=ws,
                        env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "BUILD_SHARED_DIR": str(shared)},
                        capture_output=True,
                        text=True,
                    )
                    self.assertEqual(p.returncode, 0, p.stderr)
                    self.assertIn("Usage:", p.stdout)
                finally:
                    rt.close()
