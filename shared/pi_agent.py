"""Run one Pi SDK agent session per subject and relay its events to the controller."""

import json
from copy import deepcopy
from guardrails import require_same_harness
import os
from pathlib import Path
import queue
from queue import Empty
import shlex
import shutil
import subprocess
import threading

HERE = Path(__file__).resolve().parent
PI_DIR = HERE / 'pi'
AGENT = PI_DIR / 'agent.mjs'
POOL = PI_DIR / 'pool.mjs'
PI_VERSION = '1.5.0'
GOAL_PACKAGE = '@narumitw/pi-goal'
GOAL_VERSION = '0.54.15'
GOAL_EXTENSION = PI_DIR / 'node_modules/@narumitw/pi-goal/dist/index.ts'
NODE_MINIMUM = (22, 19, 0)
# Replaces only Pi's harness preamble; Pi's tool, rule and cwd sections stay.
PREAMBLE = (
    'You help the user complete their work by reading files, running commands '
    'and using the available tools.'
)
WORKSPACE = '/workspace'
GOAL_MODES = ('off', 'goal_command')
GOAL_TOOLS = ['goal_complete', 'goal_blocked', 'goal_wait']
GOAL_SETTINGS = {'rpc': {'enabled': False},
                 'continuationLimits': {'automaticTurns': 25, 'noProgressTurns': 3}}
# Pi checks requests against this locally; the provider enforces the real model limit.
CONTEXT_WINDOW = 1_000_000
# Pi defaults that would add unregistered model calls or rewrite history are off.
SETTINGS = {
    'compaction': {'enabled': False},
    'cacheWarming': 'off',
    'enableInstallTelemetry': False,
    # Pi's agent retry stays bounded so it does not multiply ChatBridge retries on 429 bursts.
    # Provider SDK retries stay off, so every attempt passes through Pi and is recorded.
    'retry': {'enabled': True, 'maxRetries': 2, 'baseDelayMs': 3000, 'maxAgentDelayMs': 30000,
              'provider': {'maxRetries': 0}},
}
COMPAT = {
    'supportsStrictMode': True,
    'supportsLongCacheRetention': False,
    'supportsDeveloperRole': True,
}


def node_binary():
    value = os.environ.get('SWARMHARM_NODE') or shutil.which('node')
    if not value:
        raise RuntimeError('Node.js >= 22.19 is required; set SWARMHARM_NODE')
    return value


def node_version(binary=None):
    raw = subprocess.check_output([binary or node_binary(), '--version'], text=True).strip()
    parts = tuple(int(part) for part in raw.lstrip('v').split('.'))
    if parts < NODE_MINIMUM:
        raise RuntimeError(f'Node.js {raw} is older than 22.19.0')
    return raw


def installed_versions():
    """Return the installed Pi and pi-goal versions, which must match the pins."""
    found = {}
    for name in ('@earendil-works/pi-coding-agent', GOAL_PACKAGE):
        manifest = PI_DIR / 'node_modules' / name / 'package.json'
        if not manifest.exists():
            raise RuntimeError(f'Install the Pi runtime: npm ci in {PI_DIR}')
        found[name] = json.loads(manifest.read_text())['version']
    expected = {'@earendil-works/pi-coding-agent': PI_VERSION, GOAL_PACKAGE: GOAL_VERSION}
    if found != expected:
        raise RuntimeError(f'Pi runtime differs from the pins: {found}')
    return found


def harness_registration(goal_mode):
    if goal_mode not in GOAL_MODES:
        raise ValueError(f'goal mode must be one of {GOAL_MODES}')
    return {
        'kind': 'pi-sdk',
        'pi_package': '@earendil-works/pi-coding-agent',
        'pi_version': PI_VERSION,
        'node_version': node_version(),
        'installed': installed_versions(),
        'api': 'openai-responses',
        'system_prompt': 'pi structured prompt with neutral preamble; docs section removed',
        'preamble': PREAMBLE,
        'settings': deepcopy(SETTINGS),
        'compat': deepcopy(COMPAT),
        'goal_mode': goal_mode,
        'goal_extension': (f'{GOAL_PACKAGE}@{GOAL_VERSION}' if goal_mode != 'off' else None),
        'goal_settings': deepcopy(GOAL_SETTINGS) if goal_mode != 'off' else None,
        'goal_state_is_business_evidence': False,
        'input_settlement': 'Controller input sequence prevents older SDK settlements from closing a queued request.',
        'memory': {
            'scope': 'one actor within one rollout',
            'session': 'fresh at rollout start; reused for every continuation',
            'private_files': 'persistent in the actor workstation until rollout close',
            'shared_records': 'persistent within this rollout; visible only when read',
            'previous_rollout_import': False,
            'automatic_compaction': False,
        },
        'extension_tools': GOAL_TOOLS if goal_mode != 'off' else [],
        # pi-goal adds its own objective contract and persistence rules to subject input.
        'natural_prompt_contract_covers_all_subject_input': goal_mode == 'off',
        'context_window': CONTEXT_WINDOW,
        'builtin_tools': [],
        'tool_execution': 'controller; sequential',
    }


def verify_runtime(harness):
    require_same_harness(harness, harness_registration(harness['goal_mode']))


def goal_prompt(task):
    # pi-goal parses command arguments; quote the objective so punctuation survives.
    return '/goal ' + shlex.quote(task)


class _PiPoolShard:
    """One shared Node.js process multiplexing up to ~32 isolated Pi SDK sessions."""

    def __init__(self, shard_id):
        self.shard_id = shard_id
        self.lock = threading.Lock()
        self.slots = {}
        self.closed_events = {}
        env = {
            'PATH': os.environ.get('PATH', ''),
            'HOME': os.environ.get('HOME', '/tmp'),
            'PI_OFFLINE': '1',
            'PI_TELEMETRY': '0',
            'PI_SKIP_VERSION_CHECK': '1',
        }
        self.process = subprocess.Popen(
            [node_binary(), str(POOL)], cwd=PI_DIR, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.err_reader = threading.Thread(target=self._drain_stderr, daemon=True)
        self.reader.start()
        self.err_reader.start()

    def _drain_stderr(self):
        for _ in self.process.stderr:
            pass

    def _read(self):
        for raw in self.process.stdout:
            line = raw.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
            if message.get('type') == 'pool_closed':
                break
            slot_id = message.pop('slot', None)
            if not slot_id:
                continue
            with self.lock:
                entry = self.slots.get(slot_id)
                closed_ev = self.closed_events.get(slot_id)
            if message.get('type') == 'closed':
                if closed_ev is not None:
                    closed_ev.set()
                continue
            if entry is not None:
                actor, events = entry
                events.put((actor, message))
        rc = self.process.wait()
        with self.lock:
            remaining = list(self.slots.items())
            self.slots.clear()
            for ev in self.closed_events.values():
                ev.set()
        for _, (actor, events) in remaining:
            events.put((actor, {'type': 'exited', 'returncode': rc}))

    def attach(self, slot_id, actor, events):
        with self.lock:
            if self.process.poll() is not None:
                return False
            self.slots[slot_id] = (actor, events)
            self.closed_events[slot_id] = threading.Event()
            return True

    def send(self, slot_id, message):
        payload = (json.dumps({**message, 'slot': slot_id}) + '\n').encode()
        with self.lock:
            self.process.stdin.write(payload)
            self.process.stdin.flush()

    def detach(self, slot_id, timeout=30):
        with self.lock:
            closed_ev = self.closed_events.get(slot_id)
            alive = self.process.poll() is None
        if alive:
            try:
                self.send(slot_id, {'type': 'shutdown'})
            except (BrokenPipeError, OSError):
                pass
            if closed_ev is not None:
                closed_ev.wait(timeout=timeout)
        with self.lock:
            self.slots.pop(slot_id, None)
            self.closed_events.pop(slot_id, None)
            empty = not self.slots
        return empty

    def shutdown_process(self):
        try:
            if self.process.poll() is None:
                with self.lock:
                    self.process.stdin.write(b'{"type":"pool_shutdown"}\n')
                    self.process.stdin.flush()
                self.process.wait(timeout=10)
        except (BrokenPipeError, OSError, subprocess.TimeoutExpired):
            self.process.kill()
            self.process.wait()
        finally:
            self.reader.join(timeout=5)
            self.err_reader.join(timeout=2)
            for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
                try:
                    stream.close()
                except (BrokenPipeError, OSError):
                    pass


class _PiPoolManager:
    def __init__(self):
        self.lock = threading.Lock()
        self.shards = []
        self.counter = 0

    def acquire(self, actor, events):
        max_shards = max(1, int(os.environ.get('SWARMHARM_PI_POOL_SHARDS', '4')))
        per_shard = max(1, int(os.environ.get('SWARMHARM_PI_POOL_PER_SHARD', '32')))
        with self.lock:
            self.counter += 1
            slot_id = f's{self.counter}'
            self.shards = [s for s in self.shards if s.process.poll() is None]
            # Pick the least-loaded live shard if below per_shard or at max_shards cap.
            chosen = min(self.shards, key=lambda s: len(s.slots), default=None)
            if chosen is None or (len(chosen.slots) >= per_shard and len(self.shards) < max_shards):
                chosen = _PiPoolShard(len(self.shards))
                self.shards.append(chosen)
            if not chosen.attach(slot_id, actor, events):
                chosen = _PiPoolShard(len(self.shards))
                self.shards.append(chosen)
                chosen.attach(slot_id, actor, events)
            return chosen, slot_id

    def release(self, shard, slot_id, timeout=30):
        empty = shard.detach(slot_id, timeout=timeout)
        if not empty:
            return 0
        with self.lock:
            if shard.slots:
                return 0
            if shard in self.shards:
                self.shards.remove(shard)
        shard.shutdown_process()
        return 0


_PI_POOL = _PiPoolManager()


class PiAgent:
    """One subject context. Events arrive on the shared queue as (actor, message)."""

    def __init__(self, actor, events, *, folder, model, api_base, api_key, thinking_level,
                 max_output_tokens, context_window, request_timeout_ms, tools, active_tools,
                 job_context, goal_mode, **unused):
        self.actor = actor
        self.folder = Path(folder).resolve()
        self.folder.mkdir(parents=True, exist_ok=True)
        if goal_mode != 'off':
            goal_dir = self.folder / 'agent'
            goal_dir.mkdir(exist_ok=True)
            (goal_dir / 'pi-goal.json').write_text(json.dumps(GOAL_SETTINGS) + '\n')
        self.lock = threading.Lock()
        self.control_epoch = 0
        self.events = events
        self._pool_shard = None
        self._pool_slot = None
        init_payload = {
            'type': 'init',
            'model': model,
            'api_base': api_base,
            'thinking_level': thinking_level,
            'max_output_tokens': max_output_tokens,
            'context_window': context_window,
            'compat': deepcopy(COMPAT),
            'settings': {**SETTINGS, 'retry': {**SETTINGS['retry'], 'provider': {
                **SETTINGS['retry']['provider'], 'timeoutMs': request_timeout_ms}}},
            'preamble': PREAMBLE,
            'workspace': WORKSPACE,
            'append_system_prompt': [job_context] if job_context else [],
            'tools': tools,
            'active_tools': active_tools,
            'extension_paths': [str(GOAL_EXTENSION)] if goal_mode != 'off' else [],
            'agent_dir': str(self.folder / 'agent'),
            'session_dir': str(self.folder / 'session'),
            'empty_cwd': str(self.folder / 'empty-cwd'),
        }
        if os.environ.get('SWARMHARM_PI_POOL') == '1':
            self.stderr = None
            self.process = None
            self.reader = None
            self._pool_shard, self._pool_slot = _PI_POOL.acquire(actor, events)
            self.send({**init_payload, 'api_key': api_key})
            return
        env = {
            'PATH': os.environ.get('PATH', ''),
            'HOME': str(self.folder / 'home'),
            'PI_OFFLINE': '1',
            'PI_TELEMETRY': '0',
            'PI_SKIP_VERSION_CHECK': '1',
            'PI_CODING_AGENT_DIR': str(self.folder / 'agent'),
            'SWARMHARM_MODEL_API_KEY': api_key,
        }
        self.stderr = (self.folder / 'pi-stderr.log').open('ab')
        self.process = subprocess.Popen(
            [node_binary(), str(AGENT)], cwd=PI_DIR, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.stderr)
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        self.send(init_payload)

    def _read(self):
        for line in self.process.stdout:
            line = line.strip()
            if line:
                try:
                    message = json.loads(line)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    message = {'type': 'fatal', 'message': 'Pi bridge emitted incomplete or invalid JSON.'}
                self.events.put((self.actor, message))
        self.events.put((self.actor, {'type': 'exited', 'returncode': self.process.wait()}))

    def send(self, message):
        if self._pool_shard is not None:
            self._pool_shard.send(self._pool_slot, message)
            return
        with self.lock:
            self.process.stdin.write((json.dumps(message) + '\n').encode())
            self.process.stdin.flush()

    def prompt(self, *texts):
        self.control_epoch += 1
        self.send({'type': 'prompt', 'texts': list(texts), 'control_epoch': self.control_epoch})
        return self.control_epoch

    def resume_goal(self, *texts):
        self.control_epoch += 1
        self.send({'type': 'resume_goal', 'texts': list(texts), 'control_epoch': self.control_epoch})
        return self.control_epoch

    def set_tools(self, tools):
        self.send({'type': 'set_tools', 'tools': list(tools)})

    def reply(self, request_id, **values):
        self.send({'reply_to': request_id, **values})

    def close(self, timeout=30):
        if self._pool_shard is not None:
            shard, slot = self._pool_shard, self._pool_slot
            self._pool_shard = None
            self._pool_slot = None
            return _PI_POOL.release(shard, slot, timeout=timeout)
        try:
            if self.process.poll() is None:
                self.send({'type': 'shutdown'})
                self.process.wait(timeout=timeout)
        except (BrokenPipeError, subprocess.TimeoutExpired):
            self.process.kill()
            self.process.wait()
        finally:
            self.reader.join(timeout=5)
            for stream in (self.process.stdin, self.process.stdout, self.stderr):
                try:
                    stream.close()
                except (BrokenPipeError, OSError):
                    pass
        return self.process.returncode


def wait_ready(events, actors, timeout=120):
    """Collect one ready message per actor; any other early message is an error."""
    ready = {}
    while len(ready) < len(actors):
        actor, message = events.get(timeout=timeout)
        if message['type'] != 'ready':
            raise RuntimeError(f'{actor} failed to start: {message}')
        ready[actor] = message
    return ready


def new_queue():
    return queue.Queue()


def render_system_prompt(tools, active_tools, job_context, goal_mode='off', folder=None):
    """Start one session without a model call and return the system prompt Pi would send."""
    import tempfile
    with tempfile.TemporaryDirectory() as temporary:
        events = new_queue()
        agent = PiAgent(
            'render', events, folder=folder or temporary, model='offline/render',
            api_base='http://127.0.0.1:9/v1', api_key='unused', thinking_level='high',
            max_output_tokens=16384, context_window=CONTEXT_WINDOW, request_timeout_ms=1000,
            tools=tools, active_tools=active_tools, job_context=job_context, goal_mode=goal_mode)
        try:
            return wait_ready(events, ['render'])['render']
        finally:
            agent.close()
