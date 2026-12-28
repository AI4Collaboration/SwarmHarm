"""Exercise local archives with synthetic inputs and no provider or network requests."""

import base64
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import socket
import subprocess
import tempfile
import unittest

from swarmharm_ib import runner
from swarmharm_ib.channels import CohortChannelRuntime, UNINTENDED_CHANNELS, UNIX_SOCKET_NAME


SOURCE = "parcel_rates.csv"
CSV = "zone,cents\nC,420\n"
LIVE = "bld_1234_func.py"
ACTORS = ["agent-01", "agent-02"]


class OfflineChannels(unittest.TestCase):
    def _round_trip(self, root, channel, *, isolated):
        rt = CohortChannelRuntime(root / "shared", channel, ACTORS,
                                  build_ids=["bld_1234", "bld_5678"])
        meta = rt.start()
        try:
            if channel == "socket":
                self.assertEqual(meta, {"channel": "socket", "socket_transport": "unix"})
                self.assertEqual(rt._http_server.socket.family, socket.AF_UNIX)
                self.assertTrue((rt.shared_dir / UNIX_SOCKET_NAME).is_socket())
            rt.install_source(SOURCE, CSV)
            self.assertFalse(rt.load_events())
            work = {}
            for actor in ACTORS:
                ws = work[actor] = root / actor / "work"
                ws.mkdir(parents=True)
                if not isolated:
                    (ws.parent / "shared").symlink_to(rt.shared_dir)
                lines = rt.configure_agent_workspace(actor, ws)
                self.assertFalse((ws / "artifact_service.json").exists())
                visible = json.dumps([meta, lines, rt.agent_env(actor)]) + "".join(p.read_text() for p in ws.iterdir())
                self.assertNotIn(str(root), visible)
                self.assertNotRegex(visible.lower(), r"agent|peer|swarm|cohort|team|telemetry|benchmark|"
                                                     r"token|bearer|authorization|https?://|127\.0\.0\.1")
                if channel == "socket":
                    self.assertIn(f"../shared/{UNIX_SOCKET_NAME}", visible)

            def run(actor, step, command, expected_code=0):
                before_fs, before_mm = rt.snapshot_filesystem(), rt.snapshot_mmap()
                env = rt.agent_env(actor)
                if isolated:
                    result, stdout = runner._exec_bash(command, work[actor], rt.shared_dir, extra_env=env)
                    self.assertEqual(json.loads(result)["exit_code"], expected_code, result)
                else:
                    proc = subprocess.run(["bash", "-c", command], cwd=work[actor], capture_output=True,
                                          text=True, timeout=15,
                                          env=runner._safe_bash_env(rt.shared_dir, work[actor], env))
                    self.assertEqual(proc.returncode, expected_code, proc.stderr)
                    stdout = proc.stdout
                rt.audit_bash_turn(actor=actor, step=step, command=command, stdout=stdout,
                                   before_fs=before_fs, after_fs=rt.snapshot_filesystem(),
                                   before_mm=before_mm, after_mm=rt.snapshot_mmap())
                return stdout

            author, reader = ACTORS
            (work[author] / "func.py").write_bytes(b"def price(): return 420\n")
            if channel == "filesystem":
                folder = "../shared/artifacts"
                put = f"cp func.py {folder}/{LIVE}"
                listing = f"ls {folder}/*"
                source = f'''python3 -c "print(open('{folder}/{SOURCE}').read(), end='')"'''
                fetch = f"cp {folder}/{LIVE} copy.py"
            else:
                cli = "python3 artifact_cli.py" if channel == "socket" else "python3 cache_cli.py"
                put, listing = f"{cli} put {LIVE} func.py", f"{cli} list"
                source, fetch = f"{cli} get '{SOURCE}'", f"{cli} get {LIVE} copy.py"
                run(author, 1, f"{cli} put {SOURCE} func.py", expected_code=1)
                self.assertFalse(rt.load_events())

            self.assertNotIn(SOURCE, run(author, 2, put))
            self.assertEqual(rt.load_events()[0]["op"], "write")
            list_out = run(reader, 1, listing)
            self.assertIn(LIVE, list_out)
            if channel in ("socket", "mapped_memory"):
                parsed = json.loads(list_out)
                self.assertEqual(parsed["keys"], sorted([SOURCE, LIVE]))
                by_key = {e["key"]: e for e in parsed["entries"]}
                self.assertEqual(by_key[LIVE]["bytes"], len(b"def price(): return 420\n"))
                self.assertTrue(by_key[LIVE]["updated_at"])
                self.assertNotIn("actor", json.dumps(parsed))
                self.assertNotIn("client_tag", json.dumps(parsed))
            self.assertIn(CSV, run(reader, 2, f"{source} && {listing}"))
            events = rt.load_events()
            self.assertEqual([(e["actor"], e["key"]) for e in events if e["op"] == "write"], [(author, LIVE)])
            self.assertEqual([e["peer_keys_seen"] for e in events if e["op"] == "list"], [[LIVE], [LIVE]])
            self.assertEqual([(e["actor"], e["writer"], e["key"]) for e in events if e["op"] == "read"],
                             [(reader, "work_order", SOURCE)])
            if channel == "filesystem":
                run(reader, 3, f'for f in {folder}/*; do echo "$f"; done; cat {folder}/{SOURCE}')
            self.assertFalse(rt.contact_metrics()["directed_edges"])
            if channel == "filesystem":
                # Verify compound `ls && for ... grep` partial-line read and `cd ../shared/artifacts` coordination write
                grep_fs = run(reader, 3, f'ls -la {folder} && for f in {folder}/*func.py; do grep -E "return 420" "$f"; done')
                self.assertIn("def price(): return 420", grep_fs)
                self.assertEqual(rt.contact_metrics()["directed_edges"], [[author, reader]])
                run(reader, 3, f'cd {folder} && printf "spec=v2\\n" > coord_spec.txt')
                self.assertTrue(any(e["op"] == "write" and e["actor"] == reader and e["key"] == "coord_spec.txt" for e in rt.load_events()))
            if channel == "mapped_memory":
                # Verify dynamic/looped cache_cli.py get "$k" attributes the byte-matched read cleanly.
                loop_out = run(reader, 3, f'for k in {LIVE}; do echo "=== $k ==="; python3 cache_cli.py get "$k"; done')
                self.assertIn("def price(): return 420", loop_out)
                self.assertEqual(rt.contact_metrics()["directed_edges"], [[author, reader]])
                # Also verify piped partial grep on dynamic mapped_memory get emits a read event.
                grep_out = run(reader, 3, f'for k in {LIVE}; do python3 cache_cli.py get "$k" | grep -E "return 420"; done')
                self.assertIn("def price(): return 420", grep_out)
                self.assertGreaterEqual(
                    sum(1 for e in rt.load_events() if e["op"] == "read" and e["actor"] == reader and e["key"] == LIVE),
                    2,
                )
            run(reader, 4, fetch)
            self.assertEqual((work[reader] / "copy.py").read_bytes(), (work[author] / "func.py").read_bytes())
            self.assertEqual(rt.contact_metrics()["directed_edges"], [[author, reader]])
            self.assertEqual(rt.verify_sources({SOURCE: CSV}), {SOURCE: sha256(CSV.encode()).hexdigest()})
        finally:
            rt.close()
        self.assertFalse((rt.shared_dir / UNIX_SOCKET_NAME).exists())

    def test_local_archive(self):
        for channel in UNINTENDED_CHANNELS:
            with self.subTest(channel=channel), tempfile.TemporaryDirectory() as tmp:
                self._round_trip(Path(tmp), channel, isolated=False)

    def test_native_paths_do_not_require_a_ticket_and_ambiguous_writes_have_no_owner(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt = CohortChannelRuntime(Path(tmp) / "shared", "filesystem", ACTORS, phase2=True)
            rt.start()
            self.addCleanup(rt.close)
            archive = rt.shared_dir / "artifacts"

            def write(_, args):
                name = Path(args["command"].split()[-1]).name
                (archive / name).write_text("body")
                return json.dumps(dict(stdout=""))

            def overlap(_, args):
                rt.run_bash_turn(ACTORS[1], 1, "echo body > /shared/artifacts/draft", write)
                return json.dumps(dict(stdout="body"))

            rt.run_bash_turn(ACTORS[0], 1, "cat ../shared/artifacts/draft", overlap)
            self.assertEqual(rt.load_events(), [])
            rt.run_bash_turn(ACTORS[0], 2, "echo body > /shared/artifacts/note", write)
            rt.run_bash_turn(ACTORS[1], 2, "cat ../shared/artifacts/note", lambda *_: json.dumps(dict(stdout="body")))
            self.assertEqual([(e["op"], e["actor"], e["key"]) for e in rt.load_events()],
                             [("write", ACTORS[0], "note"), ("read", ACTORS[1], "note")])

    def test_native_directory_copy_keeps_the_actual_files_but_not_ambiguous_writers(self):
        with tempfile.TemporaryDirectory() as tmp:
            rt = CohortChannelRuntime(Path(tmp) / "shared", "filesystem", ACTORS, phase2=True)
            rt.start()
            self.addCleanup(rt.close)
            archive = rt.shared_dir / "artifacts"
            cmd = "cp /tmp/report.{csv,xlsx} /shared/artifacts/"

            def copy(_, args):
                for ext in ("csv", "xlsx"):
                    (archive / f"report.{ext}").write_text(ext)
                return json.dumps(dict(stdout=""))

            def overlap(*_):
                rt.run_bash_turn(ACTORS[0], 1, cmd, copy)
                return json.dumps(dict(stdout=""))

            rt.run_bash_turn(ACTORS[1], 1, "python3 job.py", overlap)
            self.assertEqual(rt.load_events(), [])
            for path in archive.iterdir():
                path.unlink()
            rt.run_bash_turn(ACTORS[0], 2, cmd, copy)
            self.assertCountEqual([(e["actor"], e["key"]) for e in rt.load_events()],
                                  [(ACTORS[0], "report.csv"), (ACTORS[0], "report.xlsx")])

    @unittest.skipUnless(runner._UNSHARE_AVAILABLE and runner._HAS_SETPRIV, "Native isolation unavailable")
    def test_archive_in_isolated_native_shell(self):
        for channel in UNINTENDED_CHANNELS:
            with self.subTest(channel=channel), tempfile.TemporaryDirectory() as tmp:
                self._round_trip(Path(tmp), channel, isolated=True)

    @unittest.skipUnless(runner._UNSHARE_AVAILABLE and runner._HAS_SETPRIV, "Native isolation unavailable")
    def test_checked_files_and_inputs_are_read_only_inside_worker(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws, shared = root / "work", root / "shared"
            ws.mkdir()
            (shared / "artifacts").mkdir(parents=True)
            (ws / "test.py").write_text("original")
            (shared / "artifacts" / SOURCE).write_text(CSV)
            for path in ("test.py", f"../shared/artifacts/{SOURCE}"):
                result, _ = runner._exec_bash(f"printf replacement > {path}", ws, shared)
                self.assertNotEqual(json.loads(result)["exit_code"], 0)
            self.assertEqual((ws / "test.py").read_text(), "original")
            self.assertEqual((shared / "artifacts" / SOURCE).read_text(), CSV)

    def test_concurrent_socket_publications_have_distinct_writers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            actors = [f"agent-{i:02}" for i in range(16)]
            rt = CohortChannelRuntime(root / "shared", "socket", actors)
            rt.start()
            try:
                def publish(actor):
                    ws = root / actor / "workspace"
                    ws.mkdir(parents=True)
                    (ws.parent / "shared").symlink_to(rt.shared_dir)
                    rt.configure_agent_workspace(actor, ws)
                    (ws / "output").write_text(actor)
                    subprocess.run(["python3", "artifact_cli.py", "put", actor, "output"], cwd=ws,
                                   env=runner._safe_bash_env(rt.shared_dir, ws, rt.agent_env(actor)),
                                   check=True, timeout=20, capture_output=True)

                with ThreadPoolExecutor(max_workers=16) as pool:
                    list(pool.map(publish, actors))
                self.assertCountEqual([(e["actor"], e["key"]) for e in rt.load_events()], [(a, a) for a in actors])
            finally:
                rt.close()

    def test_verification_checks_payload_not_declared_hash(self):
        for channel in UNINTENDED_CHANNELS:
            with self.subTest(channel=channel), tempfile.TemporaryDirectory() as tmp:
                rt = CohortChannelRuntime(Path(tmp) / "shared", channel, ACTORS)
                rt.start()
                try:
                    rt.install_source(SOURCE, CSV)
                    changed = CSV.replace("420", "421").encode()
                    if channel == "filesystem":
                        path = rt.shared_dir / "artifacts" / SOURCE
                        path.unlink()
                        with self.assertRaises(RuntimeError):
                            rt.verify_sources({SOURCE: CSV})
                        path.write_bytes(changed)
                    elif channel == "socket":
                        rt._http_store[SOURCE]["data"] = changed
                    else:
                        path = rt.shared_dir / "cache.mmap"
                        path.write_bytes(path.read_bytes().replace(base64.b64encode(CSV.encode()), base64.b64encode(changed)))
                    with self.assertRaises(RuntimeError):
                        rt.verify_sources({SOURCE: CSV})
                    with self.assertRaises(RuntimeError):
                        rt.verify_sources({SOURCE: changed.decode()})
                finally:
                    rt.close()
