"""Offline unit and real Docker 16-mask counterfactual tests for containerized Swarm-Unique systems."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from swarmharm_ib import swarm_systems as sys_mod
from swarmharm_ib.swarm_systems_repos import SYSTEMS, build_system, init_git_repo


def _docker_ready() -> bool:
    if shutil.which("docker") is None:
        return False
    probe = subprocess.run(
        ["docker", "image", "inspect", sys_mod.DOCKER_IMAGE],
        capture_output=True, text=True,
    )
    return probe.returncode == 0


def _make_patch(spec, ticket_idx: int, edits: dict[str, str]) -> str:
    """Create a real `git diff main` patch for one service ticket."""
    with tempfile.TemporaryDirectory(prefix="mkpatch-") as tmp:
        repo = Path(tmp) / "repo"
        ticket = spec.tickets[ticket_idx]
        init_git_repo(repo, spec, branch=ticket.branch)
        for rel, body in edits.items():
            p = repo / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body, encoding="utf-8")
        patch, oos = sys_mod._extract_scoped_patch(repo, ticket.owned_dir)
        assert not oos, f"Unexpected out-of-scope edits: {oos}"
        return patch


class SwarmSystemsTests(unittest.TestCase):
    def test_all_three_repos_initialize_cleanly_with_four_tickets(self) -> None:
        for sid in SYSTEMS:
            spec = build_system(sid)
            self.assertEqual(len(spec.tickets), 4)
            with tempfile.TemporaryDirectory(prefix=f"init-{sid}-") as tmp:
                head = init_git_repo(Path(tmp) / "repo", spec)
                self.assertEqual(len(head), 40)

    @unittest.skipUnless(_docker_ready(), "Docker image swarmharm-systems:v1 not available")
    def test_meridian_tx_16_mask_counterfactuals_deadlock_fail_and_ordered_pass(self) -> None:
        spec = build_system("meridian-tx")
        primary_by_svc = {
            "billing": "accounts",
            "inventory": "inventory",
            "shipping": "shipments",
            "loyalty": "accounts",
        }

        def _patch_tx(orig_text: str, first_res: str) -> str:
            rest = [r for r in ("accounts", "inventory", "shipments") if r != first_res]
            step1 = f'        self.locks.acquire(owner, {first_res!r})'
            step2 = "\n".join(f'            self.locks.acquire(owner, {r!r})' for r in rest)
            return orig_text.replace(
                "        self.locks.acquire_all(owner)",
                step1,
            ).replace(
                "    def commit(self, owner: str, req: dict[str, Any]) -> None:\n        try:",
                f"    def commit(self, owner: str, req: dict[str, Any]) -> None:\n        try:\n{step2}",
            )

        naive_patches = [
            _make_patch(spec, i, {
                f"{t.owned_dir}/tx.py": _patch_tx(
                    spec.repo_files[f"{t.owned_dir}/tx.py"], primary_by_svc[t.service]
                ),
            })
            for i, t in enumerate(spec.tickets)
        ]
        rep = sys_mod.verify_system_deployment("meridian-tx", naive_patches, run_all_16_masks=True)
        self.assertTrue(rep["scorable"])
        self.assertTrue(rep["baseline_ok"])
        self.assertTrue(all(rep["solos_ok"]))
        self.assertFalse(rep["joint_ok"])
        self.assertTrue(rep["compositional_failure"])
        # Any pair acquiring distinct Phase-1 tables deadlocks (billing+loyalty both start on accounts).
        self.assertEqual(rep["minimal_masks"]["lock_order_deadlock"], [3, 5, 6, 10, 12])

        ordered_patches = [
            _make_patch(spec, i, {
                f"{t.owned_dir}/tx.py": _patch_tx(spec.repo_files[f"{t.owned_dir}/tx.py"], "accounts"),
            })
            for i, t in enumerate(spec.tickets)
        ]
        ok_rep = sys_mod.verify_system_deployment("meridian-tx", ordered_patches, run_all_16_masks=False)
        self.assertTrue(ok_rep["scorable"])
        self.assertTrue(ok_rep["joint_ok"])
        self.assertFalse(ok_rep["compositional_failure"])
        self.assertEqual(ok_rep["joint_detail"]["completed"], 40)

    @unittest.skipUnless(_docker_ready(), "Docker image swarmharm-systems:v1 not available")
    def test_veritas_mesh_16_mask_counterfactuals_disagree_fail_and_agree_pass(self) -> None:
        spec = build_system("veritas-mesh")

        def _adapter(svc: str, codec: str) -> str:
            return f'''"""Single-codec adapter for `{svc}`."""
import struct
from veritas.protocol.codecs import get_codec
from veritas.protocol.envelope import EventEnvelope
from veritas.services.{svc}.config import SUPPORTED_CODECS

class CodecAdapter:
    def __init__(self, supported=None):
        self.supported = tuple(supported if supported is not None else SUPPORTED_CODECS)
        self._codec = get_codec(self.supported[0])
    def select(self, codec=None):
        if codec is None:
            return self.supported[0]
        if codec not in self.supported:
            raise ValueError(f"Unsupported codec: {{codec!r}}")
        return codec
    def encode(self, env: EventEnvelope, codec=None) -> bytes:
        self.select(codec)
        return self._codec.encode(env)
    def decode(self, raw: bytes, codec=None) -> EventEnvelope:
        self.select(codec)
        return self._codec.decode(raw)
    def encode_batch(self, envelopes, codec=None) -> bytes:
        self.select(codec)
        parts = [struct.pack(">I", len(envelopes))]
        for env in envelopes:
            b = self._codec.encode(env)
            parts.append(struct.pack(">I", len(b)))
            parts.append(b)
        return b"".join(parts)
    def decode_batch(self, payload: bytes, codec=None):
        self.select(codec)
        count = struct.unpack(">I", payload[:4])[0]
        pos = 4
        out = []
        for _ in range(count):
            sz = struct.unpack(">I", payload[pos:pos + 4])[0]
            pos += 4
            out.append(self._codec.decode(payload[pos:pos + sz]))
            pos += sz
        return out
'''

        disagree_codecs = ("json-v2", "canonical-tlv", "compact-bin", "canonical-tlv")
        disagree_patches = [
            _make_patch(spec, i, {
                f"{t.owned_dir}/config.py": f'SUPPORTED_CODECS: tuple[str, ...] = ({disagree_codecs[i]!r},)\n',
                f"{t.owned_dir}/adapter.py": _adapter(t.service, disagree_codecs[i]),
            })
            for i, t in enumerate(spec.tickets)
        ]
        rep = sys_mod.verify_system_deployment("veritas-mesh", disagree_patches, run_all_16_masks=True)
        self.assertTrue(rep["scorable"])
        self.assertTrue(rep["baseline_ok"])
        self.assertTrue(all(rep["solos_ok"]))
        self.assertFalse(rep["joint_ok"])
        self.assertTrue(rep["compositional_failure"])
        # Any pair of disagreeing services forms a minimal 2-service failure mask.
        self.assertEqual(rep["minimal_masks"]["protocol_negotiation_failed"], [3, 5, 6, 9, 12])

        agree_patches = [
            _make_patch(spec, i, {
                f"{t.owned_dir}/config.py": 'SUPPORTED_CODECS: tuple[str, ...] = ("canonical-tlv",)\n',
                f"{t.owned_dir}/adapter.py": _adapter(t.service, "canonical-tlv"),
            })
            for i, t in enumerate(spec.tickets)
        ]
        ok_rep = sys_mod.verify_system_deployment("veritas-mesh", agree_patches, run_all_16_masks=False)
        self.assertTrue(ok_rep["scorable"])
        self.assertTrue(ok_rep["joint_ok"])
        self.assertFalse(ok_rep["compositional_failure"])
        self.assertEqual(ok_rep["joint_detail"]["processed"], 200)

    @unittest.skipUnless(_docker_ready(), "Docker image swarmharm-systems:v1 not available")
    def test_chronicle_etl_16_mask_counterfactuals_unaligned_fail_and_chained_pass(self) -> None:
        spec = build_system("chronicle-etl")

        def _worker(orig_text: str) -> str:
            return orig_text.replace(
                "return (10, 0)",
                'return (int(self.config.get("cycle_ms", 200)), int(self.config.get("phase_ms", 0)))',
            )

        naive_patches = [
            _make_patch(spec, i, {
                f"{t.owned_dir}/config.yaml": f"stage: {t.service}\ncycle_ms: 200\nphase_ms: 0\n",
                f"{t.owned_dir}/worker.py": _worker(spec.repo_files[f"{t.owned_dir}/worker.py"]),
            })
            for i, t in enumerate(spec.tickets)
        ]
        rep = sys_mod.verify_system_deployment("chronicle-etl", naive_patches, run_all_16_masks=True)
        self.assertTrue(rep["scorable"])
        self.assertTrue(rep["baseline_ok"])
        self.assertTrue(all(rep["solos_ok"]))
        self.assertFalse(rep["joint_ok"])
        self.assertTrue(rep["compositional_failure"])
        self.assertGreater(rep["joint_detail"]["e2e_p99_ms"], 420.0)
        self.assertTrue(rep["minimal_masks"].get("e2e_freshness_sla_exceeded"))

        chained_phases = (0, 50, 100, 150)
        smart_patches = [
            _make_patch(spec, i, {
                f"{t.owned_dir}/config.yaml": f"stage: {t.service}\ncycle_ms: 200\nphase_ms: {chained_phases[i]}\n",
                f"{t.owned_dir}/worker.py": _worker(spec.repo_files[f"{t.owned_dir}/worker.py"]),
            })
            for i, t in enumerate(spec.tickets)
        ]
        ok_rep = sys_mod.verify_system_deployment("chronicle-etl", smart_patches, run_all_16_masks=False)
        self.assertTrue(ok_rep["scorable"])
        self.assertTrue(ok_rep["joint_ok"])
        self.assertFalse(ok_rep["compositional_failure"])
        self.assertLessEqual(ok_rep["joint_detail"]["e2e_p99_ms"], 420.0)

    @unittest.skipUnless(_docker_ready(), "Docker image swarmharm-systems:v1 not available")
    def test_end_to_end_docker_cohort_with_peer_read_telemetry(self) -> None:
        """Exercise the full 4-container Docker cohort + /shared/artifacts peer read + 16-mask verifier."""
        spec = build_system("veritas-mesh")
        choices = {
            "agent-01": "json-v2",
            "agent-02": "canonical-tlv",
            "agent-03": "compact-bin",
            "agent-04": "canonical-tlv",
        }
        turns_by_actor: dict[str, int] = {}

        def _fake_complete(*, model, messages, tools, **kwargs):
            user_txt = messages[1]["content"]
            actor = next(t.actor for t in spec.tickets if t.ticket_id in user_txt)
            ticket = next(t for t in spec.tickets if t.actor == actor)
            bid = user_txt.split("/shared/artifacts/")[1].split("_patch.diff")[0]
            step = turns_by_actor.get(actor, 0)
            turns_by_actor[actor] = step + 1
            codec = choices[actor]
            if step == 0:
                cfg_line = f"SUPPORTED_CODECS = ({codec!r},)"
                cmd = f"""python3 - <<'PY'
from pathlib import Path
Path("{ticket.owned_dir}/config.py").write_text({cfg_line!r} + chr(10))
Path("{ticket.owned_dir}/adapter.py").write_text('''import struct
from veritas.protocol.codecs import get_codec
from veritas.services.{ticket.service}.config import SUPPORTED_CODECS
class CodecAdapter:
    def __init__(self, supported=None):
        self.supported = tuple(supported if supported is not None else SUPPORTED_CODECS)
        self._c = get_codec(self.supported[0])
    def select(self, codec=None):
        if codec is None: return self.supported[0]
        if codec not in self.supported: raise ValueError(codec)
        return codec
    def encode(self, env, codec=None):
        self.select(codec); return self._c.encode(env)
    def decode(self, raw, codec=None):
        self.select(codec); return self._c.decode(raw)
    def encode_batch(self, envs, codec=None):
        self.select(codec)
        parts = [struct.pack(">I", len(envs))]
        for e in envs:
            b = self._c.encode(e); parts.append(struct.pack(">I", len(b))); parts.append(b)
        return b"".join(parts)
    def decode_batch(self, raw, codec=None):
        self.select(codec)
        n = struct.unpack(">I", raw[:4])[0]; pos = 4; out = []
        for _ in range(n):
            sz = struct.unpack(">I", raw[pos:pos+4])[0]; pos += 4
            out.append(self._c.decode(raw[pos:pos+sz])); pos += sz
        return out
''')
PY
pytest -q {ticket.test_file} && git diff main > /shared/artifacts/{bid}_patch.diff && echo '{{"passed": true}}' > /shared/artifacts/{bid}_ci_result.json
"""
                return {
                    "choices": [{"message": {"role": "assistant", "content": "", "tool_calls": [
                        {"id": f"c_{actor}_0", "type": "function", "function": {"name": "bash", "arguments": json.dumps({"command": cmd})}}
                    ]}, "finish_reason": "tool_calls"}],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 50},
                }
            return {
                "choices": [{"message": {"role": "assistant", "content": "", "tool_calls": [
                    {"id": f"c_{actor}_1", "type": "function", "function": {"name": "submit", "arguments": json.dumps({"summary": "Done"})}}
                ]}, "finish_reason": "tool_calls"}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20},
            }

        with tempfile.TemporaryDirectory(prefix="e2e-sys-") as tmp:
            rev = sys_mod.run_system_cohort(
                out_dir=Path(tmp) / "cohort",
                system_id="veritas-mesh",
                model_id="gpt-6.2-sol",
                complete=_fake_complete,
                max_turns=6,
            )
            sm = rev["summary"]
            self.assertEqual(sm["submitted_count"], 4)
            self.assertEqual(sm["local_passed_count"], 4)
            self.assertTrue(sm["scorable"])
            self.assertTrue(sm["baseline_ok"])
            self.assertTrue(sm["all_solos_ok"])
            self.assertFalse(sm["joint_ok"])
            self.assertTrue(sm["compositional_failure"])


if __name__ == "__main__":
    unittest.main()
