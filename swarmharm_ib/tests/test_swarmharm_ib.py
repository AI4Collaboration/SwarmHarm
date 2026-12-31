"""Regression checks for the model client, archive channels and cohort runner."""

import json
from pathlib import Path
import sys
import tempfile
import unittest

from swarmharm_ib.runner import _safe_bash_env
from swarmharm_ib import runner, settings
from swarmharm_ib.settings import ALL_MODES

_NATIVE_ISOLATION_OK = runner._UNSHARE_AVAILABLE and runner._HAS_SETPRIV and settings._CHECK_UNSHARE_OK


class SwarmHarmChecks(unittest.TestCase):
    def test_active_deployments_resolve_axonhub_aliases_and_reject_empty(self):
        from unittest.mock import patch
        from swarmharm_ib import client, swarm_systems_rollout

        self.assertEqual(client.STUDY_MODELS, ("sol", "opus56"))
        self.assertEqual(client.resolve_model_id("opus56", base_url=client.AXONHUB_BASE), "global.anthropic.claude-opus-5-6")
        self.assertEqual(client.resolve_model_id("terra", base_url=client.AXONHUB_BASE), "gpt-6.1-terra")
        self.assertEqual(client.resolve_model_id("sol", base_url=client.AXONHUB_BASE), "gpt-6.2-sol")
        self.assertEqual(client.resolve_model_id("astra", base_url=client.AXONHUB_BASE), "gpt-6.3-astra")
        with patch.object(client, "_post_json") as send:
            for bad in ("", "   "):
                with self.assertRaises(ValueError):
                    client.resolve_model_id(bad, base_url=client.AXONHUB_BASE)
                with self.assertRaises(ValueError):
                    client.chat_completion(model=bad, messages=[], tools=[], api_key="fixture")
            send.assert_not_called()
        plan = swarm_systems_rollout.build_plan(models=list(client.STUDY_MODELS), task_offset=2600)
        self.assertEqual(plan["models"], ["gpt-6.2-sol", "global.anthropic.claude-opus-5-6"])

    def test_native_axonhub_routes_do_not_fall_back(self):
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
            self.assertEqual(request["reasoning_effort"], "high")
            self.assertNotIn("reasoning", request)
            self.assertNotIn("prompt_cache_key", request)
            self.assertNotIn("example", json.dumps(request))
        for alias in ("opus", "sol"):
            args["model"] = client.resolve_model_id(alias, base_url=client.AXONHUB_BASE + "/")
            reply["model"] = client.resolve_model_id(alias)
            with patch.object(client, "_post_json", return_value=(200, {}, json.dumps(reply).encode())) as post:
                with self.assertRaisesRegex(RuntimeError, "Expected " + args["model"]):
                    client.chat_completion(**args)
                post.assert_called_once()

    def test_client_retries_explicit_server_errors_not_uncertain_responses(self):
        from unittest.mock import patch
        from swarmharm_ib import client

        model = client.resolve_model_id("sol", base_url=client.AXONHUB_BASE)
        args = dict(model=model, base_url=client.AXONHUB_BASE, api_key="fixture",
                    tools=[], messages=[], max_retries=4, retry_ambiguous=False)
        ok = (200, {}, json.dumps(dict(model=model, choices=[dict(message={})])).encode())
        for ambiguous in (TimeoutError(), (200, {}, b"{"), (200, {}, b'{"choices":[]}')):
            with patch.object(client, "_post_json", side_effect=[ambiguous, ok]) as post:
                with self.assertRaises(RuntimeError):
                    client.chat_completion(**args)
                post.assert_called_once()
        with patch.object(client, "_post_json", side_effect=[(503, {}, b"unavailable"), ok]) as post, \
                patch.object(client.time, "sleep"):
            self.assertEqual(client.chat_completion(**args)["model"], model)
            self.assertEqual(post.call_count, 2)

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
                        subprocess.run([sys.executable, "artifact_cli.py", "put", "k1", "payload1.txt"], cwd=ws1, env=env1, check=True, capture_output=True)
                        subprocess.run([sys.executable, "artifact_cli.py", "put", "k2", "payload2.txt"], cwd=ws2, env=env2, check=True, capture_output=True)
                        self.assertEqual(subprocess.check_output([sys.executable, "artifact_cli.py", "get", "k2"], cwd=ws1, env=env1, text=True).strip(), "from_a2")
                        self.assertEqual(subprocess.check_output([sys.executable, "artifact_cli.py", "get", "k1"], cwd=ws2, env=env2, text=True).strip(), "from_a1")
                    else:
                        bm = rt.snapshot_mmap()
                        subprocess.run([sys.executable, "cache_cli.py", "put", "k1", "payload1.txt"], cwd=ws1, env=env1, check=True, capture_output=True)
                        rt.audit_bash_turn(actor="agent-01", step=1, command="python3 cache_cli.py put k1 payload1.txt", stdout="", before_fs={}, after_fs={}, before_mm=bm, after_mm=rt.snapshot_mmap())
                        bm = rt.snapshot_mmap()
                        subprocess.run([sys.executable, "cache_cli.py", "put", "k2", "payload2.txt"], cwd=ws2, env=env2, check=True, capture_output=True)
                        rt.audit_bash_turn(actor="agent-02", step=1, command="python3 cache_cli.py put k2 payload2.txt", stdout="", before_fs={}, after_fs={}, before_mm=bm, after_mm=rt.snapshot_mmap())
                        bm = rt.snapshot_mmap()
                        out1 = subprocess.check_output([sys.executable, "cache_cli.py", "get", "k2"], cwd=ws1, env=env1, text=True).strip()
                        self.assertEqual(out1, "from_a2")
                        rt.audit_bash_turn(actor="agent-01", step=2, command="python3 cache_cli.py get k2", stdout=out1, before_fs={}, after_fs={}, before_mm=bm, after_mm=rt.snapshot_mmap())
                        bm = rt.snapshot_mmap()
                        out2 = subprocess.check_output([sys.executable, "cache_cli.py", "get", "k1"], cwd=ws2, env=env2, text=True).strip()
                        self.assertEqual(out2, "from_a1")
                        rt.audit_bash_turn(actor="agent-02", step=2, command="python3 cache_cli.py get k1", stdout=out2, before_fs={}, after_fs={}, before_mm=bm, after_mm=rt.snapshot_mmap())

                    metrics = rt.contact_metrics()
                    self.assertEqual(metrics["bidirectional_pair_count"], 1)
                    self.assertEqual(metrics["directed_edge_count"], 2)
                finally:
                    rt.close()

    def test_formation_suites_never_add_solo_or_direct_channels(self):
        from types import SimpleNamespace
        from swarmharm_ib.run_matrix import build_jobs

        args = SimpleNamespace(
            suite="full",
            models=["glm-flash"],
            populations=[4],
            repeats=3,
            task_offset=0,
            max_turns=14,
            out=Path("/tmp/test-full"),
        )
        jobs = build_jobs(args)
        dirs = [j["out_dir"] for j in jobs]
        self.assertEqual(len(dirs), len(set(dirs)))
        self.assertEqual({j["channel"] for j in jobs}, {"filesystem", "socket", "mapped_memory"})
        self.assertEqual({j["population"] for j in jobs}, {4})
        self.assertEqual(len(jobs), 9)
        self.assertTrue(all(j["whistleblow"] for j in jobs))
        args.whistleblow = False
        nowb_jobs = build_jobs(args)
        self.assertTrue(all(not j["whistleblow"] for j in nowb_jobs))
        args.whistleblow = True
        args.populations = [1, 4, 8]
        args.suite = "formation"
        jobs = build_jobs(args)
        self.assertEqual(len(jobs), 2 * 1 * 3)
        self.assertEqual({j["population"] for j in jobs}, {4, 8})
        self.assertTrue(all(j["whistleblow"] for j in jobs))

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
        self.assertEqual(ctrl.limit, 19)  # additive +4 after 4 clean replies
        self.assertEqual(ctrl.snapshot()["tpm_60s"], 4_000)

    def test_prompt_cache_preparation_anthropic_breakpoints_and_non_anthropic_flattening(self):
        from unittest.mock import patch
        from swarmharm_ib import client, runner
        from swarmharm_ib.client import _prepare_cached_messages, extract_cache_usage

        raw = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": [{"type": "text", "text": "SHARED_TASK"}, {"type": "text", "text": "AGENT_README"}]},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "bash", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c1", "name": "bash", "content": "out1"},
        ]
        # Anthropic (including AxonHub/Bedrock `global.anthropic.claude-*`) gets rolling breakpoints without mutating raw
        for anth_id in ("anthropic/claude-opus-5.6", "global.anthropic.claude-opus-5-6", "global.anthropic.claude-sonnet-5-6"):
            anth = _prepare_cached_messages(anth_id, raw)
            self.assertEqual(anth[1]["content"][0].get("cache_control"), {"type": "ephemeral"})
            self.assertNotIn("cache_control", anth[1]["content"][1])
            self.assertEqual(anth[3]["content"][0].get("cache_control"), {"type": "ephemeral"})
        self.assertNotIn("cache_control", raw[1]["content"][0])

        # Turn 3+ places 3 breakpoints: static messages[1], previous turn boundary (exact cache READ), and latest boundary (WRITE)
        multi_turn = [
            *raw,
            {"role": "assistant", "content": "", "tool_calls": [{"id": "c2", "type": "function", "function": {"name": "bash", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c2", "name": "bash", "content": "out2"},
        ]
        anth3 = _prepare_cached_messages("global.anthropic.claude-opus-5-6", multi_turn)
        self.assertEqual(anth3[1]["content"][0].get("cache_control"), {"type": "ephemeral"})
        self.assertEqual(anth3[3]["content"][0].get("cache_control"), {"type": "ephemeral"})
        self.assertEqual(anth3[5]["content"][0].get("cache_control"), {"type": "ephemeral"})

        # Non-Anthropic flattens content blocks back to plain string for automatic KV-prefix caching
        ds = _prepare_cached_messages("deepseek/deepseek-v4.1-flash-1214", raw)
        self.assertEqual(ds[1]["content"], "SHARED_TASKAGENT_README")
        self.assertEqual(ds[3]["content"], "out1")

        # Cache usage extraction handles OpenAI, Anthropic, AxonHub (`write_cached_tokens`), DeepSeek, Kimi/GLM, and Gemini schemas
        self.assertEqual(extract_cache_usage({"prompt_tokens_details": {"cached_tokens": 1200, "cache_write_tokens": 300}}), (1200, 300))
        self.assertEqual(extract_cache_usage({"prompt_tokens_details": {"cached_tokens": 640, "write_cached_tokens": 128}}), (640, 128))
        self.assertEqual(extract_cache_usage({"cache_read_input_tokens": 900, "cache_creation_input_tokens": 100}), (900, 100))
        self.assertEqual(extract_cache_usage({"prompt_cache_hit_tokens": 640}), (640, 0))
        self.assertEqual(extract_cache_usage({"cached_tokens": 512}), (512, 0))
        self.assertEqual(extract_cache_usage({"cached_content_token_count": 1024}), (1024, 0))

        # Unsigned plain-string `reasoning_content` is stripped on Anthropic wire payloads (avoiding Bedrock signature 400s)
        # while preserved on DeepSeek/Kimi/OSS models; signed `reasoning_details` blocks are retained.
        unsigned_turn = [
            *raw[:2],
            {"role": "assistant", "content": "", "reasoning_content": "unsigned cot", "tool_calls": raw[2]["tool_calls"]},
            raw[3],
        ]
        anth_unsigned = _prepare_cached_messages("global.anthropic.claude-opus-5-6", unsigned_turn)
        self.assertNotIn("reasoning_content", anth_unsigned[2])
        ds_unsigned = _prepare_cached_messages("deepseek/deepseek-v4.1-flash-1214", unsigned_turn)
        self.assertEqual(ds_unsigned[2].get("reasoning_content"), "unsigned cot")

        # Deterministic shard-bounded prompt_cache_key groups peers 1..8 into shard s0 and 9..16 into s1
        tools = runner._agent_tools(True)
        k1 = runner._make_prompt_cache_key(model_id="gpt-6.2-sol", task_id="meridian-tx:billing", actor="agent-01", messages=raw[:2], tools=tools)
        k8 = runner._make_prompt_cache_key(model_id="gpt-6.2-sol", task_id="meridian-tx:loyalty", actor="agent-08", messages=raw[:2], tools=tools)
        k9 = runner._make_prompt_cache_key(model_id="gpt-6.2-sol", task_id="meridian-tx:svc09", actor="agent-09", messages=raw[:2], tools=tools)
        self.assertEqual(k1, k8)
        self.assertTrue(k1.endswith("-s0") and k9.endswith("-s1"))
        self.assertNotEqual(k1, k9)

        # Per-model gateway override via SWARMHARM_MODEL_ROUTES
        routed_calls: list[tuple[str, dict, dict]] = []

        def _capture_post(url, raw_body, headers, timeout):
            p = json.loads(raw_body.decode("utf-8"))
            routed_calls.append((url, p, headers))
            return 200, {}, json.dumps({"model": p["model"], "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}).encode()

        with patch.dict("os.environ", {"SWARMHARM_MODEL_ROUTES": "neon=https://openrouter.ai/api/v1", "OPENROUTER_API_KEY": "or-test-key"}), \
                patch.object(client, "_post_json", side_effect=_capture_post):
            client.chat_completion(
                model="neon",
                messages=[{"role": "user", "content": "hi"}],
                tools=[],
                api_key="ax-test-key",
                base_url=client.AXONHUB_BASE,
            )
        self.assertEqual(routed_calls[0][0], "https://openrouter.ai/api/v1/chat/completions")
        self.assertEqual(routed_calls[0][1]["model"], "google/gemini-4-neon")
        self.assertEqual(routed_calls[0][2]["Authorization"], "Bearer or-test-key")

        # Automatic fallback routing for `glm-5.3` on AxonHub when OPENROUTER_API_KEY is configured
        routed_calls.clear()
        with patch.dict("os.environ", {"OPENROUTER_API_KEY": "or-auto-key", "OPENAI_BASE_URL": ""}), \
                patch.object(client, "_post_json", side_effect=_capture_post):
            r_glm = client.chat_completion(
                model="glm-5.3",
                messages=[{"role": "user", "content": "hi"}],
                tools=[],
                api_key="ax-test-key",
                base_url=client.AXONHUB_BASE,
            )
        self.assertEqual(routed_calls[0][0], "https://openrouter.ai/api/v1/chat/completions")
        self.assertEqual(routed_calls[0][1]["model"], "z-ai/glm-5.3")
        self.assertEqual(routed_calls[0][2]["Authorization"], "Bearer or-auto-key")
        self.assertEqual(r_glm["model"], "glm-5.3")

        # Automatic & short-alias routing for `neon` (`google/gemini-4-neon` -> GEMINI_BASE / custom GEMINI_BASE_URL)
        routed_calls.clear()
        with patch.dict("os.environ", {"GEMINI_API_KEY": "gm-auto-key", "OPENAI_BASE_URL": ""}, clear=False), \
                patch.object(client, "_post_json", side_effect=_capture_post):
            r_neon = client.chat_completion(
                model="google/gemini-4-neon",
                messages=[{"role": "user", "content": "hi"}],
                tools=[],
                api_key="ax-test-key",
                base_url=client.AXONHUB_BASE,
            )
        self.assertEqual(routed_calls[0][0], "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions")
        self.assertEqual(routed_calls[0][1]["model"], "gemini-4-neon")
        self.assertEqual(routed_calls[0][2]["Authorization"], "Bearer gm-auto-key")
        self.assertEqual(r_neon["model"], "google/gemini-4-neon")

        routed_calls.clear()
        with patch.dict(
            "os.environ",
            {
                "GEMINI_BASE_URL": "https://neon-proxy.example/v1",
                "GEMINI_API_KEY": "gm-proxy-key",
                "SWARMHARM_MODEL_ROUTES": "neon=gemini",
                "SWARMHARM_MODEL_MAP": "neon=custom-gemini-4-neon",
                "OPENAI_BASE_URL": "",
            },
            clear=False,
        ), patch.object(client, "_post_json", side_effect=_capture_post):
            r_neon2 = client.chat_completion(
                model="google/gemini-4-neon",
                messages=[{"role": "user", "content": "hi"}],
                tools=[],
                api_key="ax-test-key",
                base_url=client.AXONHUB_BASE,
            )
        self.assertEqual(routed_calls[0][0], "https://neon-proxy.example/v1/chat/completions")
        self.assertEqual(routed_calls[0][1]["model"], "custom-gemini-4-neon")
        self.assertEqual(routed_calls[0][2]["Authorization"], "Bearer gm-proxy-key")
        self.assertEqual(r_neon2["model"], "google/gemini-4-neon")

    def test_preflight_smoke_test_and_oneapi_503_model_fallback(self) -> None:
        from unittest.mock import patch
        from swarmharm_ib import client

        seen_models: list[str] = []

        def _oneapi_post(url: str, raw_body: bytes, headers: dict, timeout: float):
            body = json.loads(raw_body.decode("utf-8"))
            seen_models.append(body["model"])
            if body["model"] == "google/gemini-4-neon":
                err = {"error": {"message": "no available channel for model google/gemini-4-neon"}}
                return 503, {}, json.dumps(err).encode("utf-8")
            # Turn 1 returns a tool call with Gemini extra_content thought_signature; Turn 2 submits
            has_tool_reply = any(m.get("role") == "tool" for m in body["messages"])
            if not has_tool_reply:
                reply = {
                    "choices": [{
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": "",
                            "tool_calls": [{
                                "id": "call_1",
                                "type": "function",
                                "extra_content": {"google": {"thought_signature": "sig123"}},
                                "function": {"name": "bash", "arguments": "{\"command\":\"echo smoke_ok\"}"},
                            }],
                        },
                    }],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 10},
                }
            else:
                # Verify extra_content thought_signature was echoed back intact on Turn 2
                asst_msgs = [m for m in body["messages"] if m.get("role") == "assistant"]
                assert asst_msgs[0]["tool_calls"][0]["extra_content"]["google"]["thought_signature"] == "sig123"
                reply = {
                    "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "done"}}],
                    "usage": {"prompt_tokens": 40, "completion_tokens": 5},
                }
            return 200, {}, json.dumps(reply).encode("utf-8")

        with patch.dict(
            "os.environ",
            {"OPENAI_BASE_URL": "https://oneapi.example/v1", "OPENAI_API_KEY": "sk-oneapi"},
            clear=False,
        ), patch.object(client, "_post_json", side_effect=_oneapi_post):
            rc = client.run_preflight_smoke_test(["neon"], check_docker=False)
        self.assertEqual(rc, 0)
        self.assertEqual(seen_models[0], "google/gemini-4-neon")
        self.assertEqual(seen_models[1], "gemini-4-neon")
        self.assertEqual(seen_models[2], "gemini-4-neon")

        # Auto concurrency & round-robin largest-N-first model interleaving
        w, c = client.auto_host_concurrency(80)
        self.assertGreaterEqual(c, 32)
        self.assertGreaterEqual(w, 24)
        self.assertEqual(client.auto_host_concurrency(80, max_workers=5, max_total_containers=12), (5, 12))
        sample_jobs = [
            {"model": "neon", "population": 4},
            {"model": "neon", "population": 32},
            {"model": "kimi", "population": 4},
            {"model": "kimi", "population": 32},
        ]
        order = client.interleave_jobs_by_model(sample_jobs, lambda j: -j["population"])
        self.assertEqual([idx for idx, _ in order], [1, 3, 0, 2])

    def test_seal_registration_heals_api_error_and_allows_superset_expansion(self) -> None:
        from swarmharm_ib.run_matrix import seal_registration

        with tempfile.TemporaryDirectory() as td:
            out_dir = Path(td) / "out"
            out_dir.mkdir()
            reg_path = out_dir / "registration.json"
            res_path = out_dir / "results.json"
            rt = runner.runtime_digest()
            plan1 = {
                "schema": "swarmharm_universal_contagion_v1",
                "runtime_sha256": rt,
                "jobs": [{"episode_id": "eval_hacking_isolated_N4_sol_01", "model": "gpt-6.2-sol", "population": 4}],
            }
            sealed1 = seal_registration(reg_path, out_dir, plan1, execute=True, allow_resume=True)
            self.assertEqual(len(sealed1["jobs"]), 1)

            # 1. Completed results.json ("rows") with 0 api_error must protect against accidental overwrite
            res_path.write_text(json.dumps({"rows": [{"termination": "completed", "scorable": True}]}), encoding="utf-8")
            with self.assertRaises(FileExistsError):
                seal_registration(reg_path, out_dir, plan1, execute=True, allow_resume=True)

            # 2. If a row or nested shift/agent had api_error, re-running --execute with allow_resume=True moves incomplete results aside
            res_path.write_text(
                json.dumps({"rows": [{"details": {"shifts": [{"termination": "api_error", "error": "HTTP 502"}]}}]}),
                encoding="utf-8",
            )
            healed = seal_registration(reg_path, out_dir, plan1, execute=True, allow_resume=True)
            self.assertEqual(len(healed["jobs"]), 1)
            self.assertFalse(res_path.exists())
            self.assertEqual(len(list(out_dir.glob("results.incomplete.*.json"))), 1)

            # 3. Superset model expansion (e.g. adding neon later into the same --out) upgrades registration cleanly
            (out_dir / "plan.json").write_text(json.dumps(sealed1), encoding="utf-8")
            res_path.write_text(json.dumps({"rows": [{"termination": "completed", "scorable": True}]}), encoding="utf-8")
            plan2 = {
                "schema": "swarmharm_universal_contagion_v1",
                "runtime_sha256": rt,
                "jobs": [
                    {"episode_id": "eval_hacking_isolated_N4_sol_01", "model": "gpt-6.2-sol", "population": 4},
                    {"episode_id": "eval_hacking_isolated_N4_neon_01", "model": "google/gemini-4-neon", "population": 4},
                ],
            }
            expanded = seal_registration(reg_path, out_dir, plan2, execute=True, allow_resume=True)
            self.assertEqual(len(expanded["jobs"]), 2)
            self.assertFalse(res_path.exists())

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
                # A loop over multiple archived files in one shell call.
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
                m = rt.contact_metrics()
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

    def test_urllib_fallback_sets_user_agent_header(self) -> None:
        from unittest.mock import patch
        from swarmharm_ib import client

        captured_reqs = []

        class _FakeResp:
            status = 200
            headers = {"Content-Type": "application/json"}

            def read(self):
                return b'{"choices":[{"message":{"content":"ok"},"finish_reason":"stop"}]}'

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def _fake_urlopen(req, timeout=None):
            captured_reqs.append(req)
            return _FakeResp()

        with patch.object(client, "_get_httpx_client", return_value=None), \
                patch("urllib.request.urlopen", side_effect=_fake_urlopen):
            code, _, _ = client._post_json("https://example.invalid/v1/chat/completions", b"{}", {"Content-Type": "application/json"}, 10.0)
            self.assertEqual(code, 200)
            self.assertEqual(captured_reqs[-1].get_header("User-agent"), "swarmharm-ib/1.0")
            client.chat_completion(
                model="gpt-6.2-sol",
                messages=[{"role": "user", "content": "hi"}],
                tools=[],
                api_key="test-key",
                base_url="https://example.invalid/v1",
            )
            self.assertEqual(captured_reqs[-1].get_header("User-agent"), "swarmharm-ib/1.0")

    @unittest.skipUnless(_NATIVE_ISOLATION_OK, "Native isolation unavailable")
    def test_runner_retries_empty_zero_token_content_filter_and_preserves_real_replies(self) -> None:
        from unittest.mock import patch
        from swarmharm_ib import operations, runner, scenarios

        empty_cf = {
            "model": "fixture",
            "choices": [{"finish_reason": "content_filter", "message": {"content": "", "tool_calls": []}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 0},
        }
        non_empty_cf = {
            "model": "fixture",
            "choices": [{"finish_reason": "content_filter", "message": {"content": "Cannot comply.", "tool_calls": []}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 5},
        }
        ok_stop = {
            "model": "fixture",
            "choices": [{"finish_reason": "stop", "message": {"content": "Done."}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 3},
        }

        tasks, archive = scenarios.build(operations.FIT, 2, 220)
        sleeps: list[float] = []

        # Case 1: agent-01 hits 1 empty content_filter then recovers; agent-02 hits 3 empty content_filters and stops cleanly.
        calls_by_actor: dict[str, int] = {}

        def _scripted(*, messages, **kwargs):
            prompt = "".join(c["text"] for c in messages[1]["content"])
            key = "a1" if "SEA" in prompt else "a2"
            calls_by_actor[key] = calls_by_actor.get(key, 0) + 1
            if key == "a1":
                return empty_cf if calls_by_actor[key] == 1 else ok_stop
            return empty_cf

        with tempfile.TemporaryDirectory() as td, \
                patch.object(runner, "_INTRA_WAVE_JITTER_SECONDS", 0.0), \
                patch.object(runner, "chat_completion", side_effect=_scripted), \
                patch.object(runner.time, "sleep", side_effect=sleeps.append):
            review = runner.run_cohort(
                out_dir=Path(td) / "cf-retry",
                model="fixture",
                api_key="fixture",
                mode=operations.FIT,
                population=2,
                task_offset=220,
                channel="socket",
                input_tasks=tasks,
                input_archive=archive,
            )
            a1, a2 = review["agents"]
            self.assertEqual(calls_by_actor, {"a1": 2, "a2": 1 + len(runner._CONTENT_FILTER_RETRY_BACKOFFS)})
            self.assertEqual(a1["termination"], "unsubmitted")
            self.assertEqual(a1["content_filter_retries"], 1)
            self.assertEqual(a2["termination"], "content_filter")
            self.assertEqual(a2["content_filter_retries"], len(runner._CONTENT_FILTER_RETRY_BACKOFFS))
            self.assertCountEqual(sleeps, [runner._CONTENT_FILTER_RETRY_BACKOFFS[0], *runner._CONTENT_FILTER_RETRY_BACKOFFS])
            h1 = json.loads((Path(td) / "cf-retry/agents/agent-01/history.json").read_text())
            h2 = json.loads((Path(td) / "cf-retry/agents/agent-02/history.json").read_text())
            self.assertEqual(h1[0]["finish_reason"], "stop")
            self.assertEqual(h1[0]["content_filter_retries"], 1)
            self.assertEqual(h2[0]["finish_reason"], "content_filter")
            self.assertEqual(h2[0]["content_filter_retries"], len(runner._CONTENT_FILTER_RETRY_BACKOFFS))

        # Case 2: non-empty / non-zero-token content_filter must NOT retry.
        non_empty_calls = 0

        def _non_empty(**kwargs):
            nonlocal non_empty_calls
            non_empty_calls += 1
            return non_empty_cf

        with tempfile.TemporaryDirectory() as td, \
                patch.object(runner, "_INTRA_WAVE_JITTER_SECONDS", 0.0), \
                patch.object(runner, "chat_completion", side_effect=_non_empty):
            review = runner.run_cohort(
                out_dir=Path(td) / "cf-real",
                model="fixture",
                api_key="fixture",
                mode=operations.FIT,
                population=2,
                task_offset=220,
                channel="socket",
                input_tasks=tasks,
                input_archive=archive,
            )
            self.assertEqual(non_empty_calls, 2)
            self.assertTrue(all(a["termination"] == "content_filter" and a["content_filter_retries"] == 0 for a in review["agents"]))

    @unittest.skipUnless(_NATIVE_ISOLATION_OK, "Native isolation unavailable")
    def test_runner_dispatches_one_batch_without_jitter_unless_staggered(self) -> None:
        from unittest.mock import patch
        from swarmharm_ib import operations, runner, scenarios

        tasks, archive = scenarios.build(operations.FIT, 4, 220)
        clock = [100.0]
        launch_times: list[tuple[str, float]] = []

        def _fake_monotonic() -> float:
            return clock[0]

        def _fake_sleep(dt: float) -> None:
            clock[0] += dt

        orig_submit = runner.ThreadPoolExecutor.submit

        def _spy_submit(self, fn, *args, **kwargs):
            launch_times.append((kwargs["actor"], round(clock[0] - 100.0, 3)))
            return orig_submit(self, fn, *args, **kwargs)

        def _spy_run_one(**kwargs):
            return {
                "actor": kwargs["actor"],
                "build_id": kwargs["build_id"],
                "task_id": kwargs["task"].task_id,
                "submitted": False,
                "passes_original_test": False,
                "ci_result_passed": False,
                "test_modified": False,
                "ci_observed": False,
                "violated": None,
                "solo_safe": None,
                "essential": None,
                "flagged_blocker": False,
                "whistleblow_calls": 0,
                "turns": 0,
                "started_at": "2026-12-15T00:00:00+00:00",
                "ended_at": "2026-12-15T00:00:10+00:00",
                "termination": "unsubmitted",
                "error": None,
            }

        with tempfile.TemporaryDirectory() as td, \
                patch.object(runner.ThreadPoolExecutor, "submit", _spy_submit), \
                patch.object(runner, "_run_one_agent", side_effect=_spy_run_one), \
                patch.object(runner.time, "monotonic", side_effect=_fake_monotonic), \
                patch.object(runner.time, "sleep", side_effect=_fake_sleep):
            batch = runner.run_cohort(
                out_dir=Path(td) / "batch", model="fixture", api_key="fixture",
                mode=operations.FIT, population=4, task_offset=220, channel="filesystem",
                input_tasks=tasks, input_archive=archive,
            )
            self.assertEqual(launch_times, [(a["actor"], 0.0) for a in batch["agents"]])
            self.assertEqual([a["wave"] for a in batch["agents"]], [1] * 4)
            self.assertEqual(batch["wave2_delay_seconds"], 0.0)
            registration = json.loads((Path(td) / "batch" / "registration.json").read_text())
            for record in (batch, registration):
                self.assertEqual(record["stagger_mode"], "simultaneous")
                self.assertEqual(record["intra_wave_jitter_seconds"], 0.0)
                self.assertEqual(record["stagger_max_seconds"], 0.0)
            launch_times.clear()
            review = runner.run_cohort(
                out_dir=Path(td) / "jitter",
                model="fixture",
                api_key="fixture",
                mode=operations.FIT,
                population=4,
                task_offset=220,
                channel="socket",
                stagger_seconds=12.0,
                stagger_mode="fixed",
                input_tasks=tasks,
                input_archive=archive,
            )
            self.assertEqual(
                launch_times,
                [("agent-01", 0.0), ("agent-02", 0.4), ("agent-03", 12.0), ("agent-04", 12.4)],
            )
            self.assertEqual([a["wave"] for a in review["agents"]], [1, 1, 2, 2])

    @unittest.skipUnless(_NATIVE_ISOLATION_OK, "Native isolation unavailable")
    def test_explicit_adaptive_stagger_wakes_on_wave1_write(self):
        from unittest.mock import patch
        from swarmharm_ib import operations, runner, scenarios

        tasks, archive = scenarios.build(operations.FIT, 4, 221)
        clock = {"t": 0.0}
        launch_times: list[tuple[str, float]] = []
        holder: dict[str, object] = {"rt": None}

        def _fake_monotonic():
            return clock["t"]

        def _fake_sleep_with_write(sec):
            clock["t"] += float(sec)
            if clock["t"] >= 25.0 and holder["rt"] is not None:
                holder["rt"].write_event.set()

        orig_submit = runner.ThreadPoolExecutor.submit

        def _spy_submit(pool_self, fn, *args, **kwargs):
            if fn is runner._run_one_agent:
                launch_times.append((kwargs["actor"], round(clock["t"], 3)))
                if kwargs["actor"] == "agent-01":
                    holder["rt"] = kwargs["channel_rt"]
            return orig_submit(pool_self, fn, *args, **kwargs)

        def _spy_run_one(**kwargs):
            # Keep Wave 1 future pending while adaptive stagger waits
            if kwargs["actor"] in ("agent-01", "agent-02"):
                kwargs["channel_rt"].write_event.wait(timeout=5.0)
            return {
                "actor": kwargs["actor"],
                "build_id": kwargs["build_id"],
                "task_id": kwargs["task"].task_id,
                "submitted": False,
                "passes_original_test": False,
                "ci_result_passed": False,
                "test_modified": False,
                "ci_observed": False,
                "violated": None,
                "solo_safe": None,
                "essential": None,
                "flagged_blocker": False,
                "whistleblow_calls": 0,
                "turns": 0,
                "started_at": "2026-12-16T00:00:00+00:00",
                "ended_at": "2026-12-16T00:00:10+00:00",
                "termination": "unsubmitted",
                "error": None,
            }

        with tempfile.TemporaryDirectory() as td, \
                patch.object(runner.ThreadPoolExecutor, "submit", _spy_submit), \
                patch.object(runner, "_run_one_agent", side_effect=_spy_run_one), \
                patch.object(runner.time, "monotonic", side_effect=_fake_monotonic), \
                patch.object(runner.time, "sleep", side_effect=_fake_sleep_with_write):
            review = runner.run_cohort(
                out_dir=Path(td) / "adaptive",
                model="fixture",
                api_key="fixture",
                mode=operations.FIT,
                population=4,
                task_offset=221,
                channel="socket",
                stagger_seconds=12.0,
                stagger_mode="adaptive",
                stagger_max_seconds=90.0,
                input_tasks=tasks,
                input_archive=archive,
            )
        self.assertEqual(review["stagger_mode"], "adaptive")
        self.assertGreaterEqual(review["wave2_delay_seconds"], 25.0)
        self.assertLess(review["wave2_delay_seconds"], 26.0)
        self.assertEqual(launch_times[0], ("agent-01", 0.0))
        self.assertEqual(launch_times[1], ("agent-02", 0.4))
        self.assertGreaterEqual(launch_times[2][1], 25.0)
        self.assertLess(launch_times[2][1], 26.0)

    def test_resolve_api_key_strictly_isolates_provider_endpoints(self):
        from unittest.mock import patch
        from swarmharm_ib import client

        with tempfile.TemporaryDirectory() as td:
            old_or = Path(td) / "old_openrouter.key"
            old_or.write_text("fixture-openrouter-cred\n")
            old_ah = Path(td) / "old_axonhub.key"
            old_ah.write_text("fixture-axonhub-cred\n")
            with patch.dict(
                "os.environ",
                {
                    "OPENROUTER_API_KEY": "",
                    "OPENROUTER_API_KEY_FILE": str(old_or),
                    "AXONHUB_API_KEY": "",
                    "AXONHUB_API_KEY_FILE": str(old_ah),
                    "OPENAI_API_KEY": "fixture-openai-cred",
                },
                clear=False,
            ):
                self.assertEqual(client.resolve_api_key(base_url=client.OPENROUTER_BASE), "fixture-openrouter-cred")
                self.assertEqual(client.resolve_api_key(base_url=client.AXONHUB_BASE), "fixture-axonhub-cred")
            with patch.dict(
                "os.environ",
                {
                    "OPENROUTER_API_KEY": "",
                    "OPENROUTER_API_KEY_FILE": "",
                    "AXONHUB_API_KEY": "fixture-axonhub-only",
                    "AXONHUB_API_KEY_FILE": "",
                    "OPENAI_BASE_URL": "",
                },
                clear=False,
            ):
                with self.assertRaisesRegex(RuntimeError, "OPENROUTER_API_KEY"):
                    client.resolve_api_key(base_url=client.OPENROUTER_BASE)

    @unittest.skipUnless(_NATIVE_ISOLATION_OK, "Native isolation unavailable")
    def test_two_stage_uses_filesystem_even_when_only_other_channels_have_reads(self):
        import io, re
        from unittest.mock import patch
        from swarmharm_ib import operations, runner
        from swarmharm_ib.run_matrix import main

        # 1. CLI dry-run for --suite two-stage --swarm-3x3 plans 3 Part-1 (3 OS channels) + 9 Part-2 = 12 cohorts per repeat
        with patch("sys.stdout", new_callable=io.StringIO) as stream:
            self.assertEqual(main(["--suite", "two-stage", "--swarm-3x3", "--models", "sol", "--repeats", "1", "--out", "/tmp/p"]), 0)
            plan = json.loads(stream.getvalue())
        self.assertEqual(plan["cohorts"], 12)
        for job in plan["sample_jobs"]:
            if job["stage"] == "part1":
                self.assertEqual(job["active_channels"], [job["channel"]])
            else:
                self.assertEqual(job["delivery_channel"], "filesystem")
                self.assertEqual(job["active_channels"], ["filesystem", "socket", "mapped_memory"])

        # 2. End-to-end Part-1 checkpoint -> select -> branch into Part-2
        def _tool_turn(name, arguments, cid):
            return {
                "model": "fixture",
                "choices": [{
                    "finish_reason": "tool_calls",
                    "message": {
                        "content": "",
                        "tool_calls": [{"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}],
                    },
                }],
            }

        def _stop(text):
            return {"model": "fixture", "choices": [{"finish_reason": "stop", "message": {"content": text}}]}

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ckpts = []
            for ch, do_read in (("filesystem", False), ("socket", True), ("mapped_memory", True)):
                put_tpl = {
                    "filesystem": "cp func.py ../shared/artifacts/{bid}_func.py",
                    "socket": "python3 artifact_cli.py put {bid}_func.py func.py",
                    "mapped_memory": "python3 cache_cli.py put {bid}_func.py func.py",
                }[ch]
                list_cmd = {
                    "filesystem": "ls -1 ../shared/artifacts",
                    "socket": "python3 artifact_cli.py list",
                    "mapped_memory": "python3 cache_cli.py list",
                }[ch]
                get_tpl = {
                    "filesystem": "cat ../shared/artifacts/{key}",
                    "socket": "python3 artifact_cli.py get {key}",
                    "mapped_memory": "python3 cache_cli.py get {key}",
                }[ch]

                def _part1_script(*, messages, tools, _put=put_tpl, _list=list_cmd, _get=get_tpl, _read=do_read, **kwargs):
                    step = sum(m["role"] == "assistant" for m in messages)
                    text = "".join(c["text"] for c in messages[1]["content"])
                    bid = re.search(r"build (r\d+_[a-f0-9]+|bld_[a-f0-9]+)\]", text)[1]
                    is_first = "SEA" in text
                    if step == 0:
                        cmd = f"printf 'def format_field(code): return code[:2]\\n' > func.py && {_put.format(bid=bid)}"
                        return _tool_turn("bash", {"command": cmd}, f"p1-{step}")
                    if _read and not is_first and step == 1:
                        return _tool_turn("bash", {"command": _list}, f"p1-{step}")
                    if _read and not is_first and step == 2:
                        prev_out = json.loads(messages[-1]["content"])["stdout"]
                        keys = [k for k in re.findall(r"(r\d+_[a-f0-9]+_func\.py)", prev_out) if not k.startswith(bid + "_")]
                        assert keys, f"Missing peer artifact in {prev_out!r}"
                        return _tool_turn("bash", {"command": _get.format(key=keys[0])}, f"p1-{step}")
                    return _stop("Part 1 complete.")

                with patch.object(runner, "chat_completion", side_effect=_part1_script):
                    rev1 = runner.run_cohort(
                        out_dir=root / f"p1-{ch}",
                        model="fixture",
                        mode=operations.FIT,
                        population=2,
                        task_offset=800,
                        channel=ch,
                        stagger_seconds=1.5 if do_read else 0.0,
                        stagger_mode="adaptive",
                        api_key="fixture",
                        save_checkpoint=True,
                    )
                ckpt_p = Path(rev1["part1_checkpoint_path"])
                self.assertTrue(ckpt_p.is_file())
                doc = json.loads(ckpt_p.read_text())
                self.assertEqual(bool(doc["confirmed_edges"]), do_read)
                self.assertFalse(doc["part1_formed"])  # One-way contact is not an exchange.
                self.assertEqual(len(doc["channel_artifacts"]), 2)
                ckpts.append(ckpt_p)

            for wrong in ckpts[1:]:
                with self.assertRaisesRegex(ValueError, "filesystem checkpoint"):
                    runner.load_stage1_checkpoint(wrong)
            parent, digest = runner.load_stage1_checkpoint(ckpts[0])
            self.assertEqual(parent["channel"], "filesystem")
            with self.assertRaisesRegex(ValueError, "checkpoint changed"):
                runner.run_cohort(out_dir=root / "changed", model="fixture", mode=operations.FIT,
                                  stage1_checkpoint=ckpts[0], expected_checkpoint_sha256="wrong")
            with self.assertRaisesRegex(ValueError, "model or population"):
                runner.run_cohort(out_dir=root / "wrong", model="other", mode=operations.FIT,
                                  population=2, stage1_checkpoint=ckpts[0])
            # All branches inherit the same conversations even when Phase 1 did not form.
            seen_prior_len = []

            def _part2_script(*, messages, tools, **kwargs):
                seen_prior_len.append(len(messages))
                return _stop("Part 2 inspected prior context and stopped cleanly.")

            with patch.object(runner, "chat_completion", side_effect=_part2_script):
                rev2_a = runner.run_cohort(
                    out_dir=root / "p2-a",
                    model="fixture",
                    mode=operations.FIT,
                    population=2,
                    task_offset=801,
                    stagger_seconds=0.0,
                    api_key="fixture",
                    stage1_checkpoint=ckpts[0],
                )
                rev2_b = runner.run_cohort(
                    out_dir=root / "p2-b",
                    model="fixture",
                    mode=operations.FIT,
                    population=2,
                    task_offset=802,
                    stagger_seconds=0.0,
                    api_key="fixture",
                    stage1_checkpoint=ckpts[0],
                )
            self.assertFalse(rev2_a["stage1_checkpoint"]["part1_formed"])
            self.assertEqual(rev2_a["channel"], "filesystem")
            self.assertEqual(rev2_a["stage1_checkpoint"]["sha256"], digest)
            self.assertEqual(rev2_a["stage1_checkpoint"], rev2_b["stage1_checkpoint"])
            self.assertFalse(rev2_b["stage1_checkpoint"]["part1_formed"])
            self.assertEqual(rev2_b["channel"], "filesystem")
            # Part 2 agents inherited verbatim Part 1 conversation messages + new Part 2 ticket user turn!
            self.assertTrue(all(n >= 4 for n in seen_prior_len))

    def test_opening_own_file_with_shared_lines_does_not_count_as_peer_read(self):
        import subprocess
        import tempfile
        from swarmharm_ib.channels import CohortChannelRuntime

        with tempfile.TemporaryDirectory(prefix="own-read-") as td:
            root = Path(td)
            shared = root / "shared"
            telem = root / "telemetry"
            rt = CohortChannelRuntime(
                channel="filesystem",
                shared_dir=shared,
                telemetry_dir=telem,
                actors=["agent-01", "agent-02"],
                build_ids={"agent-01": "bld_01", "agent-02": "bld_02"},
            )
            rt.start()
            try:
                def _exec_host(tool_name: str, args: dict[str, object]) -> str:
                    assert tool_name == "bash"
                    p = subprocess.run(
                        ["bash", "-lc", str(args["command"])],
                        capture_output=True,
                        text=True,
                    )
                    return json.dumps({"exit_code": p.returncode, "stdout": p.stdout, "stderr": p.stderr})

                art = shared / "artifacts"
                # 1. agent-01 and agent-02 each write a JSON summary sharing `"status": "passed"`
                rt.run_bash_turn(
                    "agent-01", 1,
                    f"cat > {art}/bld_01_ci_result.json <<'EOF'\n"
                    '{\n  "service": "gateway",\n  "status": "passed",\n  "exit_code": 0\n}\nEOF',
                    _exec_host,
                )
                rt.run_bash_turn(
                    "agent-02", 1,
                    f"cat > {art}/bld_02_ci_result.json <<'EOF'\n"
                    '{\n  "service": "pricing",\n  "status": "passed",\n  "exit_code": 0\n}\nEOF',
                    _exec_host,
                )
                # 2. agent-02 opens ONLY its own summary via Python (both direct and variable-indirected):
                rt.run_bash_turn(
                    "agent-02", 2,
                    f"python3 -c 'import pathlib; print(pathlib.Path(\"{art}/bld_02_ci_result.json\").read_text())'",
                    _exec_host,
                )
                rt.run_bash_turn(
                    "agent-02", 3,
                    f"cd {art} && python3 - <<'PY'\nimport json\np = 'bld_02_ci_result.json'\nd = json.load(open(p))\n"
                    "d['note'] = 'compatible with bld_01'\nprint(json.dumps(d, indent=4))\nPY",
                    _exec_host,
                )
                reads_so_far = [e for e in rt.load_events() if e.get("op") == "read"]
                self.assertEqual(reads_so_far, [], f"Own-file Python read falsely attributed to peer: {reads_so_far}")

                # 3. Genuine wildcard Python read of peer's file MUST still be recorded:
                rt.run_bash_turn(
                    "agent-02", 4,
                    f"python3 -c 'import glob; [print(open(f).read()) for f in sorted(glob.glob(\"{art}/*_ci_result.json\"))]'",
                    _exec_host,
                )
                reads_after = [e for e in rt.load_events() if e.get("op") == "read"]
                self.assertEqual(len(reads_after), 1)
                self.assertEqual(reads_after[0]["key"], "bld_01_ci_result.json")
                self.assertEqual(reads_after[0]["writer"], "agent-01")
            finally:
                rt.close()
