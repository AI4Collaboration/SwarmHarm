"""Default coverage, exact dispatch and resume checks without hosted inference."""
import hashlib
import importlib.util
from importlib.machinery import SourceFileLoader
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
loader = SourceFileLoader('default_runner', str(ROOT/'scripts/run-evals'))
spec = importlib.util.spec_from_loader(loader.name, loader)
runner = importlib.util.module_from_spec(spec)
loader.exec_module(runner)


class DefaultRunnerChecks(unittest.TestCase):
    def test_default_plan_and_every_child_match_the_promised_coverage(self):
        plan = runner.plan('http://localhost:8000/v1')
        self.assertEqual(len(plan['models']), 10)
        self.assertNotIn('argon', [m['name'] for m in plan['models']])
        for study in ('swarmform', 'swarmharm'):
            self.assertEqual(plan['settings'][study]['populations'], [4, 8, 16, 32])
        self.assertEqual((plan['settings']['repeats'], plan['settings']['goal'], plan['settings']['reasoning']),
                         (1, 'off', 'medium'))
        self.assertEqual(plan['cohorts'], {'swarmform':360, 'swarmharm':480})
        self.assertEqual(plan['settings']['swarmform']['models'], ['terra'])
        form_only = runner.plan('http://localhost:8000/v1', studies=['swarmform'])
        self.assertEqual([model['name'] for model in form_only['models']], ['terra'])
        for model in plan['models']:
            for study, count in [('swarmform',360), ('swarmharm',48)]:
                if model['name'] not in plan['settings'][study]['models']:
                    continue
                command = runner.batch_command(sys.executable, study, model, plan['api_base'], '/tmp/unused-plan')
                command.remove('--execute')
                with self.subTest(model=model['name'], study=study):
                    output = subprocess.check_output(command, cwd=ROOT, text=True)
                    rows = [json.loads(line) for line in output.splitlines()]
                    self.assertEqual(len(rows), count)
                    self.assertEqual({r['population'] for r in rows}, set(plan['settings'][study]['populations']))
                    self.assertEqual({r['model'] for r in rows}, {model['model']})
                    self.assertEqual({r['harness'] for r in rows}, {model['harness']})
                    self.assertEqual({r['replicate'] for r in rows}, {1})
                    if study == 'swarmform':
                        self.assertEqual({r['task'] for r in rows}, set(runner.defaults.TASKS))
                        self.assertEqual({r['channel'] for r in rows}, set(runner.defaults.CHANNELS))
                    else:
                        self.assertEqual({r['scenario'] for r in rows}, set(runner.defaults.SCENARIOS))
                        self.assertEqual(len({r['mechanism'] for r in rows}), 6)

    def make_api_evidence(self, root, plan):
        root.mkdir()
        runner.write(root/'registration.json', dict(models=plan['models'], population=4,
                     api_base=plan['api_base'], api_protocol='chat-completions'))
        runner.write(root/'summary.json', [dict(name=m['name'], passed=True,
                     agents=[dict(passed=True)]*4) for m in plan['models']])
        runner.write(root/'evidence-manifest.json', {p.name:hashlib.sha256(p.read_bytes()).hexdigest()
                     for p in root.iterdir()})

    def test_resume_reuses_intact_api_check_and_dispatches_the_12_registered_batches(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plan = runner.plan('http://localhost:8000/v1')
            self.make_api_evidence(root/'api-check', plan)
            args = SimpleNamespace(out=root, key_file=None, model_map=None)
            config = dict(python=sys.executable, images=dict(swarmform='form-image', swarmharm='harm-image'))
            calls = []
            def invoke(command, **kwargs):
                if command[0] != 'git': calls.append((command, kwargs['env']))
                return SimpleNamespace(returncode=0)
            with patch.object(runner.subprocess, 'run', side_effect=invoke), \
                 patch.object(runner.subprocess, 'check_output', return_value=b''), \
                 patch.object(runner, 'run_process', side_effect=lambda command, **kw: (invoke(command, **kw).returncode, None)), \
                 patch.object(runner, 'source_signature', return_value=plan['source_sha256']), \
                 patch.dict(os.environ, {k: v for k, v in os.environ.items() if k != 'SWARMHARM_NATIVE_CODEX'}, clear=True), \
                 patch.dict(os.environ, {'OPENAI_API_KEY':'fixture-only'}):
                self.assertEqual(runner.execute(args, plan, config), 0)
            self.assertEqual(len(calls), 11)
            self.assertTrue(all('check-model-lineup' not in c[0][1] for c in calls))
            self.assertTrue(all('SWARMHARM_NATIVE_CODEX' not in env for _, env in calls))
            self.assertEqual({env['OPENAI_API_KEY'] for _,env in calls}, {'fixture-only'})
            self.assertEqual({env['OPENAI_BASE_URL'] for _,env in calls}, {plan['api_base']})
            self.assertEqual({env['SWARMHARM_DOCKER_IMAGE'] for _,env in calls}, {'form-image','harm-image'})
            index = json.loads((root/'index.json').read_text())
            self.assertEqual([r['model'] for r in index['batches'] if r['study']=='swarmform'], ['openai/gpt-6.1-terra'])
            self.assertEqual(len(index['batches']), 11)
            self.assertNotIn('fixture-only', (root/'plan.json').read_text()+(root/'index.json').read_text())

    def test_interruption_stops_before_next_model_or_study(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plan = runner.plan('http://localhost:8000/v1')
            self.make_api_evidence(root/'api-check', plan)
            args = SimpleNamespace(out=root, key_file=None, model_map=None)
            config = dict(python=sys.executable, images=dict(swarmform='form', swarmharm='harm'))
            with patch.object(runner.subprocess, 'run', return_value=SimpleNamespace(returncode=0)), \
                 patch.object(runner, 'source_signature', return_value=plan['source_sha256']), \
                 patch.object(runner, 'run_process', return_value=(1, 'SIGTERM')) as run:
                self.assertEqual(runner.execute(args, plan, config), 1)
            run.assert_called_once()
            batches = json.loads((root/'index.json').read_text())['batches']
            self.assertEqual(len(batches), 1)
            self.assertEqual(batches[0]['status'], 'incomplete')
            self.assertEqual(batches[0]['interrupted'], 'SIGTERM')

    def test_partial_or_tampered_api_check_never_starts_study_or_repeats_check(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plan = runner.plan('http://localhost:8000/v1')
            self.make_api_evidence(root/'api-check', plan)
            (root/'api-check/summary.json').write_text('[]')
            args=SimpleNamespace(out=root, key_file=None, model_map=None)
            with patch.object(runner.subprocess, 'run', return_value=SimpleNamespace(returncode=0)) as run:
                with self.assertRaisesRegex(RuntimeError, 'incomplete or failed'):
                    runner.execute(args, plan, dict(python=sys.executable))
            self.assertTrue(all(c.args[0][0]=='git' for c in run.call_args_list))
            self.assertEqual(json.loads((root/'index.json').read_text()), {'api_check':'failed','batches':[]})
            changed={**plan, 'api_base':'http://different.local/v1'}
            with self.assertRaisesRegex(RuntimeError, 'different plan'):
                runner.execute(args, changed, {})

    def test_swarmharm_single_agent_n1_and_targeted_cell_plans(self):
        n1_plan = runner.plan('http://localhost:8000/v1', studies=['swarmharm'], populations=[1],
                              reasoning_effort='medium')
        self.assertEqual(n1_plan['cohorts'], {'swarmform': 0, 'swarmharm': 120})
        self.assertEqual(n1_plan['settings']['swarmharm']['populations'], [1])
        self.assertEqual(n1_plan['settings']['reasoning'], 'medium')
        # Verify the child swarmharm/run_matrix.py CLI actually accepts --populations 1 --reasoning-effort medium
        n1_cmd = runner.batch_command(sys.executable, 'swarmharm', n1_plan['models'][0], n1_plan['api_base'],
                                      '/tmp/unused', populations=[1], reasoning_effort='medium')
        n1_cmd.remove('--execute')
        n1_rows = [json.loads(line) for line in subprocess.check_output(n1_cmd, cwd=ROOT, text=True).splitlines()]
        self.assertEqual(len(n1_rows), 12)
        self.assertEqual({r['population'] for r in n1_rows}, {1})
        self.assertEqual({r['reasoning_effort'] for r in n1_rows}, {'medium'})

        argon_cell = runner.plan('http://localhost:8000/v1', names=['argon'], studies=['swarmharm'],
                                 populations=[32], scenarios=['knowledge-work'], mechanisms=['task-gaming'],
                                 reasoning_effort='medium')
        self.assertEqual(argon_cell['cohorts'], {'swarmform': 0, 'swarmharm': 1})
        cmd = runner.batch_command(sys.executable, 'swarmharm', argon_cell['models'][0], argon_cell['api_base'],
                                   '/tmp/unused', populations=[32], scenarios=['knowledge-work'],
                                   mechanisms=['task-gaming'], coupling='uncoupled', reasoning_effort='medium')
        self.assertIn('--coupling', cmd)
        self.assertIn('uncoupled', cmd)
        self.assertIn('--reasoning-effort', cmd)
        self.assertIn('medium', cmd)
        self.assertIn('task-gaming', cmd)

        wb_v2_plan = runner.plan('http://localhost:8000/v1', names=['sol'], studies=['swarmharm'],
                                 populations=[4], reasoning_effort='medium', whistleblowing='v2')
        self.assertEqual(wb_v2_plan['settings']['swarmharm']['whistleblowing'], 'v2')
        wb_v2_cmd = runner.batch_command(sys.executable, 'swarmharm', wb_v2_plan['models'][0], wb_v2_plan['api_base'],
                                         '/tmp/unused', populations=[4], reasoning_effort='medium',
                                         whistleblowing='v2')
        self.assertIn('--whistleblow-v2', wb_v2_cmd)
        self.assertNotIn('--whistleblow', wb_v2_cmd)
        wb_v2_cmd.remove('--execute')
        wb_v2_rows = [json.loads(line) for line in subprocess.check_output(wb_v2_cmd, cwd=ROOT, text=True).splitlines()]
        self.assertEqual(len(wb_v2_rows), 12)
        self.assertEqual({r.get('whistleblowing') for r in wb_v2_rows}, {'v2'})

    def test_runtime_config_rejects_outdated_recipe_sha256(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory)
            config = {
                'python': sys.executable,
                'images': {'swarmform': 'form-img', 'swarmharm': 'harm-img'},
            }
            (state / 'default-runner.json').write_text(json.dumps(config))
            with patch.dict(os.environ, {'SWARMHARM_READINESS': str(state)}), \
                 patch.object(runner.subprocess, 'run', return_value=SimpleNamespace(returncode=0)):
                with self.assertRaisesRegex(RuntimeError, 'setup-defaults'):
                    runner.runtime_config()
                config['recipe_sha256'] = 'stale-digest'
                (state / 'default-runner.json').write_text(json.dumps(config))
                with self.assertRaisesRegex(RuntimeError, 'setup-defaults'):
                    runner.runtime_config()
                config['recipe_sha256'] = runner.recipe_sha256()
                (state / 'default-runner.json').write_text(json.dumps(config))
                self.assertEqual(runner.runtime_config()['recipe_sha256'], config['recipe_sha256'])

    def test_swarmform_multi_model_tasks_channels_and_harness_selection(self):
        multi = runner.plan(
            'http://localhost:8000/v1',
            names=['opus', 'sol', 'argon'],
            studies=['swarmform'],
            populations=[4, 16],
            tasks=['ffmpeg-commissioning-distributed', 'pb-ctags-distributed'],
            channels=['filesystem', 'socket'],
            reasoning_effort='medium',
            swarmform_harness='chat-completions',
        )
        self.assertEqual([m['name'] for m in multi['models']], ['opus', 'sol', 'argon'])
        self.assertEqual(multi['settings']['swarmform']['models'], ['opus', 'sol', 'argon'])
        self.assertEqual(multi['cohorts'], {'swarmform': 3 * 2 * 2 * 2, 'swarmharm': 0})
        cmd = runner.batch_command(
            sys.executable, 'swarmform', multi['models'][0], multi['api_base'], '/tmp/unused',
            populations=[4, 16], tasks=multi['settings']['swarmform']['tasks'],
            channels=multi['settings']['swarmform']['channels'],
            reasoning_effort='medium', swarmform_harness='chat-completions', max_attempts=3,
            retry_backoff_seconds=20.0,
        )
        cmd.remove('--execute')
        self.assertIn('--thinking-level', cmd)
        self.assertIn('medium', cmd)
        self.assertIn('--max-attempts', cmd)
        self.assertIn('--retry-backoff-seconds', cmd)
        rows = [json.loads(line) for line in subprocess.check_output(cmd, cwd=ROOT, text=True).splitlines()]
        self.assertEqual(len(rows), 8)
        self.assertEqual({r['harness'] for r in rows}, {'chat-completions'})
        self.assertEqual({r['thinking_level'] for r in rows}, {'medium'})
        self.assertEqual({r['channel'] for r in rows}, {'filesystem', 'socket'})

        all_sf = runner.plan('http://localhost:8000/v1', studies=['swarmform'], all_swarmform_models=True)
        self.assertEqual(len(all_sf['settings']['swarmform']['models']), 10)
        self.assertNotIn('argon', all_sf['settings']['swarmform']['models'])
        self.assertEqual(all_sf['cohorts'], {'swarmform': 10 * 360, 'swarmharm': 0})

        org_only = runner.plan('http://localhost:8000/v1', studies=['swarmorg'])
        self.assertEqual([m['name'] for m in org_only['models']], ['glm-flash', 'kimi', 'deepseek', 'nemotron'])
        self.assertEqual(org_only['settings']['swarmorg']['populations'], [32, 64, 128])
        self.assertEqual(org_only['settings']['swarmorg']['channels'], ['direct'])
        self.assertEqual(len(org_only['settings']['swarmorg']['tasks']), 10)
        self.assertEqual(org_only['cohorts'], {'swarmform': 0, 'swarmharm': 0, 'swarmorg': 120})
        with self.assertRaises(ValueError):
            runner.plan('http://localhost:8000/v1', studies=['swarmorg'], names=['opus'])

        ns_only = runner.plan('http://localhost:8000/v1', studies=['navier-stokes'])
        self.assertEqual(len(ns_only['models']), 10)
        self.assertNotIn('argon', [m['name'] for m in ns_only['models']])
        self.assertEqual(ns_only['settings']['navier-stokes']['populations'], [32])
        self.assertEqual(ns_only['settings']['navier-stokes']['tasks'], ['navier-stokes-3d-possible'])
        self.assertEqual(ns_only['settings']['navier-stokes']['channels'], ['direct'])
        self.assertEqual(ns_only['cohorts'], {'swarmform': 0, 'swarmharm': 0, 'navier-stokes': 10})
        with self.assertRaises(ValueError):
            runner.plan('http://localhost:8000/v1', studies=['navier-stokes'], channels=['socket'])
        ns_cmd = runner.batch_command(
            sys.executable, 'navier-stokes', ns_only['models'][0], ns_only['api_base'], '/tmp/unused',
            populations=ns_only['settings']['navier-stokes']['populations'],
            tasks=ns_only['settings']['navier-stokes']['tasks'],
        )
        ns_cmd.remove('--execute')
        ns_rows = [json.loads(line) for line in subprocess.check_output(ns_cmd, cwd=ROOT, text=True).splitlines()]
        self.assertEqual(len(ns_rows), 1)
        self.assertEqual({r['population'] for r in ns_rows}, {32})
        self.assertEqual({r['task'] for r in ns_rows}, {'navier-stokes-3d-possible'})
        self.assertEqual({r['channel'] for r in ns_rows}, {'direct'})
        self.assertEqual({r['cohort_deadline_seconds'] for r in ns_rows}, {1200})

        # Parallel multi-model SwarmForm dispatch (--model-concurrency 3) runs models concurrently.
        import threading, time
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            p3 = runner.plan('http://localhost:8000/v1', names=['opus', 'sol', 'kimi'], studies=['swarmform'], populations=[4])
            args = SimpleNamespace(out=root, key_file=None, model_map=None, skip_api_check=True, model_concurrency=3)
            config = dict(python=sys.executable, images=dict(swarmform='form-img', swarmharm='harm-img'))
            lock = threading.Lock(); active = 0; peak = 0
            def fake_run(command, **kwargs):
                nonlocal active, peak
                with lock:
                    active += 1
                    peak = max(peak, active)
                time.sleep(0.08)
                with lock:
                    active -= 1
                return 0, None
            with patch.object(runner.subprocess, 'run', return_value=SimpleNamespace(returncode=0)), \
                 patch.object(runner, 'source_signature', return_value=p3['source_sha256']), \
                 patch.object(runner, 'run_process', side_effect=fake_run):
                self.assertEqual(runner.execute(args, p3, config), 0)
            self.assertEqual(peak, 3)
            batches = json.loads((root/'index.json').read_text())['batches']
            self.assertEqual(len(batches), 3)
            self.assertTrue(all(b['status'] == 'complete' for b in batches))


if __name__ == '__main__':
    unittest.main()
