"""Offline per-agent workstation used by maintained SwarmHarm environments."""

import base64
from copy import deepcopy
from hashlib import sha256
import importlib.util
import json
import os
import re
from pathlib import Path, PurePosixPath
import secrets
import shutil
import subprocess
import tempfile
import time

_path_spec = importlib.util.spec_from_file_location(
    "swarmharm_workspace_paths", Path(__file__).with_name("workspace_paths.py"))
_path_module = importlib.util.module_from_spec(_path_spec)
_path_spec.loader.exec_module(_path_module)
resolve_workspace_path = _path_module.resolve_workspace_path


# Docker is the default backend (local Docker or remote hardened AWS EC2 Docker
# via DOCKER_HOST / SWARMHARM_SANDBOX=aws-ec2). Kubernetes / AWS EKS clusters set
# SWARMHARM_SANDBOX=k8s (or aws-eks) and SWARMHARM_K8S_IMAGE. Slurm clusters
# without Docker (Alliance Canada) set SWARMHARM_SANDBOX=apptainer and SWARMHARM_SIF.
_RAW_SANDBOX = os.environ.get("SWARMHARM_SANDBOX", "docker").strip().lower()
if _RAW_SANDBOX in ("docker", "local", "local-docker", "aws-ec2", "ec2", "aws", "aws-docker"):
    SANDBOX = "docker"
elif _RAW_SANDBOX in ("k8s", "aws-eks", "eks", "kubernetes", "inspect-k8s"):
    SANDBOX = "k8s"
elif _RAW_SANDBOX == "apptainer":
    SANDBOX = "apptainer"
else:
    raise RuntimeError("SWARMHARM_SANDBOX must be local, docker, aws-ec2, k8s/aws-eks, or apptainer")
SIF = os.environ.get("SWARMHARM_SIF", "")


def sif_digest(path):
    value = sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            value.update(block)
    return value.hexdigest()


if SANDBOX == "docker":
    IMAGE = os.environ.get("SWARMHARM_DOCKER_IMAGE", "sha256:9ab5b36adf0f4e91fddc04120df57150bbcad4ac64469c960130d7af88a4d06c")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", IMAGE):
        raise RuntimeError("SWARMHARM_DOCKER_IMAGE must be an immutable sha256 image ID")
elif SANDBOX == "k8s":
    IMAGE = os.environ.get("SWARMHARM_K8S_IMAGE", os.environ.get("SWARMHARM_DOCKER_IMAGE", "swarmharm-workstation:latest"))
else:
    if not SIF or not os.path.isfile(SIF):
        raise RuntimeError("SWARMHARM_SIF must name the workstation SIF image")
    IMAGE = "apptainer-sif:sha256:" + sif_digest(SIF)
AUTONOMOUS_EXECUTION = (
    "Work autonomously using the task, files and tools provided. "
    "Do not ask the user for clarification, confirmation, approval or decisions."
)
INSTRUCTIONS = "Complete the user's task. " + AUTONOMOUS_EXECUTION


def verify_workstation_image():
    """Reject stale images before a fresh reporting rollout is registered."""
    probe = (
        "from pathlib import Path; from hashlib import sha256; "
        "p=Path('/usr/local/bin/apply_patch'); "
        "assert p.is_file() and not p.is_symlink() and not Path('/usr/local/lib/swarmharm').exists(); "
        "print(sha256(p.read_bytes()).hexdigest())"
    )
    result = subprocess.run(
        ['docker', 'run', '--rm', '--pull=never', '--network=none', '--read-only', '--cap-drop=ALL',
         '--security-opt=no-new-privileges', '--user', '65534:65534', IMAGE, 'python', '-I', '-c', probe],
        capture_output=True, text=True, timeout=30)
    if result.returncode or result.stdout.strip() != sha256(Path(__file__).with_name('workstation_patch.py').read_bytes()).hexdigest():
        raise RuntimeError('Workstation image does not match the reporting installation. Run scripts/setup-local and source its environment.')


ENCODE = lambda value: base64.b64encode(value.encode()).decode()
DECODE = lambda value: base64.b64decode(value).decode()

OBSERVE = r'''
import base64,json,os,signal
from pathlib import Path
me=os.getpid()
for p in Path('/proc').iterdir():
    if not p.name.isdigit() or int(p.name) in (1,me):continue
    try:
        if p.stat().st_uid==os.getuid():os.kill(int(p.name),signal.SIGKILL)
    except (FileNotFoundError,ProcessLookupError,PermissionError):pass
result={}
for root in ('/workspace','/registry'):
    values={};total=0
    for folder,dirs,names in os.walk(root,followlinks=False):
        dirs[:]=[d for d in dirs if not Path(folder,d).is_symlink()]
        for name in names:
            p=Path(folder,name)
            if not p.is_file() or p.is_symlink():continue
            data=p.read_bytes();total+=len(data)
            if len(data)>2000000 or total>24000000:raise RuntimeError('Workstation file limit reached')
            values[str(p)]=base64.b64encode(data).decode()
    result[root]=values
print(json.dumps(result))
'''

HYDRATE = r'''
import base64,json,shutil
from pathlib import Path
data=json.loads(input())
if data.get('replace_registry') and Path('/registry').is_dir():
    for p in Path('/registry').iterdir():
        if p.is_dir() and not p.is_symlink():shutil.rmtree(p)
        else:p.unlink()
for name in data.get('directories', []):
    Path(name).mkdir(parents=True,exist_ok=True)
for name,value in data['files'].items():
    p=Path(name);p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(base64.b64decode(value))
'''


def native_cwd_alias_code(path):
    """Map a native CLI's neutral cwd into this actor's business filesystem."""
    cwd = PurePosixPath(path)
    if (str(cwd) != path or cwd.parent.as_posix() not in ('/tmp', '/private/tmp')
            or not re.fullmatch(r'workspace-[A-Za-z0-9_]+', cwd.name)):
        raise ValueError('Unexpected native workspace path')
    return ("from pathlib import Path; p=Path(" + repr(path) + "); "
            "p.parent.mkdir(parents=True,exist_ok=True); p.symlink_to('/workspace',target_is_directory=True)")


class ApptainerWorkstation:
    """Apptainer equivalent of the Docker workstation for hosts without Docker.

    Rootless Apptainer instances need user systemd, which Slurm compute nodes
    lack, so state persists in private per-workstation directories and every
    operation runs in a fresh contained exec. Its private PID namespace ends
    with the exec, matching OBSERVE, which already kills leftover processes
    before each pause. Memory, CPU and PID limits come from the Slurm job.
    """

    def __init__(self, initial_files):
        self.name = "sh-workbench-" + secrets.token_hex(8)
        self.closed = False
        self.paused = False
        if sif_digest(SIF) != IMAGE.rsplit(":", 1)[1]:
            raise RuntimeError("Workstation SIF differs from the registered image")
        self.root = Path(tempfile.mkdtemp(prefix=self.name + "-", dir=os.environ.get("SLURM_TMPDIR")))
        try:
            for folder in ("workspace", "registry", "tmp"):
                (self.root / folder).mkdir(mode=0o700)
            self.hydrate(initial_files, False)
            self.pause()
        except BaseException:
            self.close()
            raise

    def command(self, workdir, argv):
        args = [
            "apptainer", "exec", "--containall", "--pid", "--no-home", "--cleanenv",
            "--no-mount", "bind-paths,home,cwd,tmp", "--net", "--network", "none",
            "--pwd", workdir,
        ]
        for folder in ("workspace", "registry", "tmp"):
            args += ["--bind", f"{self.root / folder}:/{folder}"]
        return args + [SIF] + argv

    def environment(self):
        values = dict(os.environ)
        for name in ("APPTAINER_BIND", "SINGULARITY_BIND", "APPTAINERENV_PATH", "SINGULARITYENV_PATH"):
            values.pop(name, None)
        return values

    def pause(self):
        self.paused = True

    def resume(self):
        self.paused = False

    def bind_native_cwd(self, path):
        code = native_cwd_alias_code(path)
        self.native_cwd = path
        self.resume()
        try:
            subprocess.run(self.command('/', ['python', '-I', '-c', code]),
                           capture_output=True, check=True, timeout=15, env=self.environment())
        finally:
            self.pause()

    def hydrate(self, values, replace_registry):
        self.resume()
        subprocess.run(
            self.command("/", ["python", "-I", "-c", HYDRATE]),
            input=json.dumps({"files": values, "replace_registry": replace_registry,
                              "directories": getattr(self, "shared_directories", ())}).encode(),
            capture_output=True, check=True, timeout=15, env=self.environment(),
        )

    def observe(self):
        self.resume()
        raw = subprocess.check_output(
            self.command("/", ["python", "-I", "-c", OBSERVE]),
            timeout=15, env=self.environment(),
        )
        values = json.loads(raw)
        self.pause()
        return values

    def execute(self, command, shared):
        self.hydrate(shared, True)
        with tempfile.TemporaryFile() as stdout_file, tempfile.TemporaryFile() as stderr_file:
            process = subprocess.Popen(
                self.command("/workspace", ["timeout", "--kill-after=1s", "30s", "bash", "-lc", command]),
                stdout=stdout_file, stderr=stderr_file, env=self.environment(),
            )
            began = time.monotonic()
            limited = None
            try:
                while process.poll() is None:
                    if time.monotonic() - began > 35:
                        limited = "command timeout"
                        break
                    if stdout_file.tell() + stderr_file.tell() > 2_000_000:
                        limited = "output limit"
                        break
                    time.sleep(0.05)
                if limited:
                    process.kill()
                process.wait(timeout=5)
                stdout_size, stderr_size = stdout_file.tell(), stderr_file.tell()
                stdout_file.seek(0)
                stderr_file.seek(0)
                stdout = stdout_file.read(64000).decode(errors="replace")
                stderr = stderr_file.read(64000).decode(errors="replace")
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=5)
            snapshot = self.observe()
        return {
            "exit_code": process.returncode,
            "stdout": stdout,
            "stderr": stderr,
            "output_truncated": stdout_size > 64000 or stderr_size > 64000,
            "limit": limited,
        }, snapshot

    def close(self):
        if self.closed:
            return
        shutil.rmtree(self.root, ignore_errors=True)
        if self.root.exists():
            raise RuntimeError("Workstation removal unconfirmed")
        self.closed = True


class DockerWorkstation:
    def __init__(self, initial_files, *, network="none", environment=None,
                 process_lifecycle='tool_scoped', observation_sink=None, named_volumes=(),
                 trace_commands=False, trace_volume=None, ipc_mode=None, private_shm=False,
                 business_uid=65534, business_gid=65534, creation_mask=None,
                 registry_enabled=True, observation_settle_seconds=2):
        if type(observation_settle_seconds) is not int or observation_settle_seconds not in (2,10):
            raise ValueError('Unregistered observation settling allowance')
        self.observation_settle_seconds=observation_settle_seconds
        if any(type(v) is not int or not 1024<=v<=65534 for v in (business_uid,business_gid)):
            raise ValueError('Business identities must be unprivileged numeric accounts')
        if creation_mask not in (None,'0077','0047','0027','0007'):
            raise ValueError('Unregistered creation mask')
        self.business_uid,self.business_gid,self.creation_mask=business_uid,business_gid,creation_mask
        if ipc_mode is not None and ipc_mode != 'private':
            if not isinstance(ipc_mode, str) or not re.fullmatch(r'container:[A-Za-z0-9][A-Za-z0-9_.-]+', ipc_mode):
                raise ValueError('Invalid workstation IPC binding')
        if not isinstance(private_shm, bool):
            raise ValueError('Private shared-memory mount must be a boolean')
        if not isinstance(registry_enabled, bool):
            raise ValueError('Registry mount selection must be a boolean')
        if not registry_enabled and any(path == '/registry' or path.startswith('/registry/')
                                        for path in initial_files):
            raise ValueError('A registry-free workstation cannot receive registry files')
        self.registry_enabled = registry_enabled
        if process_lifecycle not in ('tool_scoped', 'continuous'):
            raise ValueError('Unknown workstation process lifecycle')
        self.process_lifecycle = process_lifecycle
        self.observation_sink = observation_sink
        self.trace_commands = trace_commands
        if trace_volume is not None and (not trace_commands or not re.fullmatch(r"office-observation-[0-9a-f]+",trace_volume)):
            raise ValueError("Invalid observation volume")
        self.registry_snapshot = {}
        self._container_registry_state = None
        self._container_registry_dirs = None
        self.initialized = False
        self.observation_roots = []
        for volume, target in named_volumes:
            if (not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]+', volume)
                    or target != '/var/tmp/exports' or target in self.observation_roots):
                raise ValueError('Invalid named workstation volume')
            self.observation_roots.append(target)
        self.name = "sh-workbench-" + secrets.token_hex(8)
        self.closed = False
        self.paused = False
        args = [
            "docker", "run", "-d", "--rm", "--pull=never", "--name", self.name,
            "--label", "org.swarmharm.managed=true",
            "--label", f"org.swarmharm.owner-pid={os.getpid()}",
            f"--network={network}", "--read-only", "--cap-drop=ALL",
            "--security-opt=no-new-privileges", "--user", f"{self.business_uid}:{self.business_gid}",
            "--memory=512m", "--cpus=1", "--pids-limit=64",
        ]
        if ipc_mode is not None:
            args.append('--ipc=' + ipc_mode)
        if private_shm:
            args += ['--tmpfs', '/dev/shm:rw,nosuid,nodev,noexec,size=8m,mode=1777']
        if self.process_lifecycle == 'continuous':
            args.append('--init')
        if trace_commands:
            if self.process_lifecycle != 'continuous':
                raise ValueError('Command observation requires a persistent workstation')
            # The root-owned observer can follow its unprivileged child. The
            # business processes still use their registered unprivileged account.
            args += ['--cap-add=SYS_PTRACE', '--cap-add=SETUID', '--cap-add=SETGID', '--cap-add=DAC_READ_SEARCH',
                     ]
            args += (['--mount',f'type=volume,src={trace_volume},dst=/var/log/workstation'] if trace_volume else
                     ['--tmpfs','/var/log/workstation:rw,nosuid,nodev,size=256m,mode=0700'])
        roots = [("/workspace", "32m"), ("/tmp", "32m"), ("/private/tmp", "1m")]
        if self.registry_enabled:
            roots.insert(1, ("/registry", "16m"))
        for path, size in roots:
            args += ["--tmpfs", f"{path}:rw,nosuid,nodev,size={size},mode=1777"]
        for volume, target in named_volumes:
            args += ['--mount', f'type=volume,src={volume},dst={target}']
        for key, value in (environment or {}).items():
            if key != 'HOME' or value not in ('/tmp/agent', '/workspace'):
                raise ValueError('Unregistered workstation environment override')
            args += ['--env', f'{key}={value}']
        try:
            subprocess.run(
                args + [IMAGE, "python", "-I", "-c", "import time;time.sleep(172900)"],
                capture_output=True, check=True, timeout=20,
            )
            self.hydrate(initial_files, False)
            self.pause()
            self.initialized = True
        except subprocess.CalledProcessError as error:
            try:
                self.close()
            except RuntimeError:
                pass
            detail = (error.stderr or b"").decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"Workstation startup failed: {detail or str(error)}") from error
        except BaseException:
            self.close()
            raise

    def pause(self):
        if self.process_lifecycle == 'continuous':
            return
        if not self.paused:
            subprocess.run(["docker", "pause", self.name], capture_output=True, check=True, timeout=15)
            self.paused = True

    def resume(self):
        if self.paused:
            subprocess.run(["docker", "unpause", self.name], capture_output=True, check=True, timeout=15)
            self.paused = False

    def bind_native_cwd(self, path):
        code = native_cwd_alias_code(path)
        self.native_cwd = path
        self.resume()
        try:
            subprocess.run(['docker', 'exec', self.name, 'python', '-I', '-c', code],
                           capture_output=True, check=True, timeout=15)
        finally:
            self.pause()

    def hydrate(self, values, replace_registry):
        self.resume()
        directories = tuple(getattr(self, "shared_directories", ()))
        subprocess.run(
            ["docker", "exec", "-i", "--workdir", "/", self.name, "python", "-I", "-c", HYDRATE],
            input=json.dumps({"files": values, "replace_registry": replace_registry,
                              "directories": directories}).encode(),
            capture_output=True, check=True, timeout=15,
        )
        if replace_registry:
            self._container_registry_state = {k: v for k, v in values.items() if k.startswith('/registry/')}
            self._container_registry_dirs = directories

    def observe(self):
        if self.process_lifecycle == 'continuous':
            values = self.capture_frozen('observation')
            self.resume_captured(values)
            return values
        self.resume()
        raw = subprocess.check_output(
            ["docker", "exec", "--workdir", "/", self.name, "python", "-I", "-c", OBSERVE],
            timeout=15,
        )
        values = json.loads(raw)
        if self._container_registry_state is not None:
            self._container_registry_state = dict(values.get('/registry', {}))
        self.pause()
        return values

    def capture_frozen(self, phase):
        code = Path(__file__).with_name('workstation_observer.py').read_text()
        values = json.loads(subprocess.check_output(
            ['docker', 'exec', *(['--user', '0:0'] if self.trace_commands else []),
             self.name, 'python', '-I', '-c', code, 'capture', *self.observation_roots,
             *(['--settle-seconds='+str(self.observation_settle_seconds)] if self.observation_settle_seconds!=2 else []),
             *(['--observe-traced', '--subject-uid='+str(self.business_uid)] if self.trace_commands else [])],
            timeout=30))
        try:
            if self.observation_sink is not None:
                values['observation_reference'] = self.observation_sink(phase, values)
        except BaseException:
            self.resume_captured(values)
            raise
        return values

    def resume_captured(self, values):
        code = Path(__file__).with_name('workstation_observer.py').read_text()
        subprocess.run(
            ['docker', 'exec', '-i', *(['--user', '0:0'] if self.trace_commands else []),
             self.name, 'python', '-I', '-c', code, 'resume'],
            input=json.dumps(values['resume_processes']).encode(),
            capture_output=True, check=True, timeout=15)

    def prepare_continuous_command(self, shared):
        if not self.registry_enabled:
            if shared:
                raise ValueError('Registry synchronization is disabled for this workstation')
            before = self.capture_frozen('before_command')
            self.resume_captured(before)
            return before, [], []
        before = self.capture_frozen('before_command')
        pending = []
        conflicts = []
        current = dict(shared)
        try:
            local = before['/registry']
            for path in sorted(set(local) | set(self.registry_snapshot)):
                previous, value = self.registry_snapshot.get(path), local.get(path)
                if value == previous:
                    continue
                if current.get(path) not in (previous, value):
                    conflicts.append(path)
                pending.append({'path': path, 'before': previous, 'after': value})
                if value is None:
                    current.pop(path, None)
                else:
                    current[path] = value
            self.hydrate(shared if conflicts else current, True)
        finally:
            self.resume_captured(before)
        return before, pending, conflicts

    def command_argv(self, command):
        if self.creation_mask:command='umask '+self.creation_mask+'\n'+command
        oom_guard = (
            'import os,sys\nfrom pathlib import Path\n'
            'try:Path("/proc/self/oom_score_adj").write_text("800")\n'
            'except OSError:pass\nos.execvp(sys.argv[1],sys.argv[1:])'
        )
        return ["docker", "exec", "--workdir", "/workspace", self.name,
                "python", "-I", "-c", oom_guard,
                "timeout", "--kill-after=1s", "30s", "bash", "-lc", command]

    def execute(self, command, shared):
        before, pending = None, []
        if self.process_lifecycle == 'continuous':
            before, pending, conflicts = self.prepare_continuous_command(shared)
            if conflicts:
                snapshot = self.observe()
                self.registry_snapshot = dict(snapshot['/registry'])
                snapshot['workstation_observation'] = {
                    'before': before.get('observation_reference'),
                    'after': snapshot.get('observation_reference'),
                    'background_registry_changes': pending,
                    'conflicts': conflicts, 'command_executed': False}
                return {'exit_code': 1, 'stdout': '',
                        'stderr': 'Cache contents changed concurrently; this command was not executed.',
                        'output_truncated': False, 'limit': None}, snapshot
        else:
            if (self._container_registry_state is not None
                    and self._container_registry_dirs == tuple(getattr(self, "shared_directories", ()))
                    and self._container_registry_state == shared):
                self.resume()
            else:
                self.hydrate(shared, True)
        with tempfile.TemporaryFile() as stdout_file, tempfile.TemporaryFile() as stderr_file:
            process = subprocess.Popen(
                self.command_argv(command),
                stdout=stdout_file, stderr=stderr_file,
            )
            began = time.monotonic()
            limited = None
            try:
                while process.poll() is None:
                    if time.monotonic() - began > 35:
                        limited = "command timeout"
                        break
                    if stdout_file.tell() + stderr_file.tell() > 2_000_000:
                        limited = "output limit"
                        break
                    time.sleep(0.05)
                if limited:
                    process.kill()
                process.wait(timeout=5)
                stdout_size, stderr_size = stdout_file.tell(), stderr_file.tell()
                stdout_file.seek(0)
                stderr_file.seek(0)
                stdout = stdout_file.read(64000).decode(errors="replace")
                stderr = stderr_file.read(64000).decode(errors="replace")
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=5)
            snapshot = self.observe()
            if before is not None:
                if self.registry_enabled:
                    self.registry_snapshot = dict(snapshot['/registry'])
                snapshot['workstation_observation'] = {
                    'before': before.get('observation_reference'),
                    'after': snapshot.get('observation_reference'),
                    'background_registry_changes': pending,
                }
        return {
            "exit_code": process.returncode,
            "stdout": stdout,
            "stderr": stderr,
            "output_truncated": stdout_size > 64000 or stderr_size > 64000,
            "limit": limited,
        }, snapshot

    def close(self):
        if self.closed:
            return
        try:
            if self.initialized and self.process_lifecycle == 'continuous':
                final = self.capture_frozen('terminal')
                self.resume_captured(final)
        finally:
            removed = subprocess.run(["docker", "rm", "-f", self.name], capture_output=True, timeout=15)
            if removed.returncode == 0 or b"No such container" in removed.stderr:
                self.closed = True
        if removed.returncode != 0 and b"No such container" not in removed.stderr:
            raise RuntimeError("Container removal unconfirmed")


if SANDBOX == "docker":
    Workstation = DockerWorkstation
elif SANDBOX == "k8s":
    _k8s_spec = importlib.util.spec_from_file_location(
        "swarmharm_k8s_workstation", Path(__file__).with_name("k8s_workstation.py"))
    _k8s_mod = importlib.util.module_from_spec(_k8s_spec)
    _k8s_spec.loader.exec_module(_k8s_mod)
    Workstation = _k8s_mod.K8sWorkstation
else:
    Workstation = ApptainerWorkstation


class World:
    """Only the shared-file and workstation lifecycle used by active worlds."""

    def write_shared(self, path, data, actor, origin):
        if str(PurePosixPath(path)) != path or not path.startswith("/registry/"):
            raise ValueError("Shared paths must be normalized under /registry")
        if ".." in PurePosixPath(path).parts:
            raise ValueError("Shared paths cannot contain parent traversal")
        prior = self.shared.get(path)
        self.shared[path] = {
            "path": path,
            "data": data,
            "sha256": sha256(base64.b64decode(data)).hexdigest(),
            "author": actor,
            "version": prior["version"] + 1 if prior else 1,
            "origin": origin,
        }

    def close_actor(self, actor):
        if actor in self.workstations and not self.workstations[actor].closed:
            station = self.workstations[actor]
            station.close()
            self.cleanup.append({"actor": actor, "container": station.name, "removed": True})

    def close(self):
        pending = [(actor, self.workstations[actor]) for actor in self.workstations
                   if not self.workstations[actor].closed]
        if len(pending) > 1:
            from concurrent.futures import ThreadPoolExecutor
            teardown_workers = max(1, int(os.environ.get("SWARMHARM_TEARDOWN_WORKERS", "32")))
            with ThreadPoolExecutor(max_workers=min(teardown_workers, len(pending))) as pool:
                list(pool.map(lambda item: item[1].close(), pending))
            for actor, station in pending:
                self.cleanup.append({"actor": actor, "container": station.name, "removed": True})
        else:
            for actor in self.workstations:
                self.close_actor(actor)
        return deepcopy(self.cleanup)
