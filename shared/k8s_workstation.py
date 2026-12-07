"""Kubernetes / AWS EKS pod-backed workstation matching shared/workstation.py's interface.

Each agent runs inside a hardened, non-root, read-only Kubernetes Pod in an isolated
namespace (default ``swarmharm-sandbox``) where a NetworkPolicy blocks AWS IMDS
(169.254.169.254/32) and internet egress. Designed for high-concurrency parallel
provisioning and zero-grace teardown across AWS EKS node groups.
"""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil
import subprocess
import tempfile
import time

DEFAULT_NAMESPACE = "swarmharm-sandbox"
DEFAULT_READY_TIMEOUT = 120
DEFAULT_K8S_CONCURRENCY = 32


def _kubectl_base(context: str | None = None, namespace: str | None = None) -> list[str]:
    argv = ["kubectl"]
    ctx = context or os.environ.get("SWARMHARM_K8S_CONTEXT", "").strip()
    ns = namespace or os.environ.get("SWARMHARM_K8S_NAMESPACE", DEFAULT_NAMESPACE).strip() or DEFAULT_NAMESPACE
    if ctx:
        argv += ["--context", ctx]
    argv += ["--namespace", ns]
    return argv


def _k8s_image() -> str:
    image = os.environ.get("SWARMHARM_K8S_IMAGE", "").strip()
    if image:
        return image
    fallback = os.environ.get("SWARMHARM_DOCKER_IMAGE", "").strip()
    if fallback and not fallback.startswith("sha256:"):
        return fallback
    raise RuntimeError(
        "Set SWARMHARM_K8S_IMAGE to a pullable container registry URI (for example "
        "<account>.dkr.ecr.<region>.amazonaws.com/swarmharm-workstation@sha256:...)"
    )


def build_pod_manifest(
    name: str,
    image: str,
    *,
    namespace: str = DEFAULT_NAMESPACE,
    business_uid: int = 65534,
    business_gid: int = 65534,
    registry_enabled: bool = True,
    environment: dict[str, str] | None = None,
    cpu_request: str = "500m",
    cpu_limit: str = "1",
    memory_request: str = "256Mi",
    memory_limit: str = "512Mi",
    owner_pid: int | None = None,
    extra_labels: dict[str, str] | None = None,
    host_aliases: list[dict] | None = None,
) -> dict:
    """Build a hardened, non-root, read-only Kubernetes Pod manifest for one agent."""
    mounts = [
        {"name": "workspace", "mountPath": "/workspace"},
        {"name": "tmp", "mountPath": "/tmp"},
        {"name": "private-tmp", "mountPath": "/private/tmp"},
    ]
    volumes = [
        {"name": "workspace", "emptyDir": {"medium": "Memory", "sizeLimit": "32Mi"}},
        {"name": "tmp", "emptyDir": {"medium": "Memory", "sizeLimit": "32Mi"}},
        {"name": "private-tmp", "emptyDir": {"medium": "Memory", "sizeLimit": "1Mi"}},
    ]
    if registry_enabled:
        mounts.insert(1, {"name": "registry", "mountPath": "/registry"})
        volumes.insert(1, {"name": "registry", "emptyDir": {"medium": "Memory", "sizeLimit": "16Mi"}})

    env_list = []
    for key, value in (environment or {}).items():
        if key != "HOME" or value not in ("/tmp/agent", "/workspace"):
            raise ValueError("Unregistered workstation environment override")
        env_list.append({"name": key, "value": value})

    labels = {
        "app.kubernetes.io/part-of": "swarmharm",
        "org.swarmharm.managed": "true",
        "org.swarmharm.owner-pid": str(os.getpid() if owner_pid is None else owner_pid),
    }
    if extra_labels:
        labels.update(extra_labels)

    spec: dict = {
        "restartPolicy": "Never",
        "automountServiceAccountToken": False,
        "enableServiceLinks": False,
        "terminationGracePeriodSeconds": 1,
        "securityContext": {
            "runAsNonRoot": True,
            "runAsUser": business_uid,
            "runAsGroup": business_gid,
            "fsGroup": business_gid,
            "seccompProfile": {"type": "RuntimeDefault"},
        },
        "containers": [
            {
                "name": "workstation",
                "image": image,
                "imagePullPolicy": os.environ.get("SWARMHARM_K8S_PULL_POLICY", "IfNotPresent"),
                "command": ["python", "-I", "-c", "import time;time.sleep(172900)"],
                "workingDir": "/workspace",
                "env": env_list,
                "securityContext": {
                    "allowPrivilegeEscalation": False,
                    "readOnlyRootFilesystem": True,
                    "capabilities": {"drop": ["ALL"]},
                },
                "resources": {
                    "requests": {"cpu": cpu_request, "memory": memory_request},
                    "limits": {"cpu": cpu_limit, "memory": memory_limit},
                },
                "volumeMounts": mounts,
            }
        ],
        "volumes": volumes,
    }
    if host_aliases:
        spec["hostAliases"] = list(host_aliases)

    return {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {
            "name": name,
            "namespace": namespace,
            "labels": labels,
        },
        "spec": spec,
    }


def build_records_server_manifests(
    name: str,
    image: str,
    script_text: str,
    *,
    cohort: str,
    cohort_label_key: str = "org.swarmharm.cohort",
    port: int = 8080,
    namespace: str = DEFAULT_NAMESPACE,
    memory_limit: str = "256Mi",
    tmp_size: str = "64Mi",
    owner_pid: int | None = None,
) -> tuple[dict, dict, dict]:
    """Build hardened Pod + server-ingress + workstation-egress NetworkPolicy manifests.

    Workstations in ``cohort`` can reach ONLY this server Pod on TCP ``port`` (no peer-to-peer
    pod traffic, no internet egress, and no AWS IMDS 169.254.169.254/32 access).
    """
    pid_str = str(os.getpid() if owner_pid is None else owner_pid)
    common_labels = {
        "app.kubernetes.io/part-of": "swarmharm",
        "org.swarmharm.managed": "true",
        "org.swarmharm.owner-pid": pid_str,
        cohort_label_key: cohort,
    }
    pod = {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {
            "name": name,
            "namespace": namespace,
            "labels": {**common_labels, "org.swarmharm.role": "records-server"},
        },
        "spec": {
            "restartPolicy": "Never",
            "automountServiceAccountToken": False,
            "enableServiceLinks": False,
            "terminationGracePeriodSeconds": 1,
            "securityContext": {
                "runAsNonRoot": True,
                "runAsUser": 65534,
                "runAsGroup": 65534,
                "fsGroup": 65534,
                "seccompProfile": {"type": "RuntimeDefault"},
            },
            "containers": [
                {
                    "name": "records-server",
                    "image": image,
                    "imagePullPolicy": os.environ.get("SWARMHARM_K8S_PULL_POLICY", "IfNotPresent"),
                    "command": ["python", "-I", "-u", "-c", script_text],
                    "ports": [{"containerPort": port, "protocol": "TCP"}],
                    "securityContext": {
                        "allowPrivilegeEscalation": False,
                        "readOnlyRootFilesystem": True,
                        "capabilities": {"drop": ["ALL"]},
                    },
                    "resources": {
                        "requests": {"cpu": "250m", "memory": "128Mi"},
                        "limits": {"cpu": "1", "memory": memory_limit},
                    },
                    "volumeMounts": [{"name": "tmp", "mountPath": "/tmp"}],
                }
            ],
            "volumes": [{"name": "tmp", "emptyDir": {"medium": "Memory", "sizeLimit": tmp_size}}],
        },
    }
    server_ingress_policy = {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {
            "name": f"{name}-srv",
            "namespace": namespace,
            "labels": common_labels,
        },
        "spec": {
            "podSelector": {"matchLabels": {cohort_label_key: cohort, "org.swarmharm.role": "records-server"}},
            "policyTypes": ["Ingress", "Egress"],
            "ingress": [
                {
                    "from": [{"podSelector": {"matchLabels": {cohort_label_key: cohort, "org.swarmharm.role": "workstation"}}}],
                    "ports": [{"protocol": "TCP", "port": port}],
                }
            ],
            "egress": [],
        },
    }
    workstation_egress_policy = {
        "apiVersion": "networking.k8s.io/v1",
        "kind": "NetworkPolicy",
        "metadata": {
            "name": f"{name}-ws",
            "namespace": namespace,
            "labels": common_labels,
        },
        "spec": {
            "podSelector": {"matchLabels": {cohort_label_key: cohort, "org.swarmharm.role": "workstation"}},
            "policyTypes": ["Egress"],
            "egress": [
                {
                    "to": [{"podSelector": {"matchLabels": {cohort_label_key: cohort, "org.swarmharm.role": "records-server"}}}],
                    "ports": [{"protocol": "TCP", "port": port}],
                }
            ],
        },
    }
    return pod, server_ingress_policy, workstation_egress_policy


def _native_cwd_alias_code(path: str) -> str:
    cwd = PurePosixPath(path)
    if (
        str(cwd) != path
        or cwd.parent.as_posix() not in ("/tmp", "/private/tmp")
        or not re.fullmatch(r"workspace-[A-Za-z0-9_]+", cwd.name)
    ):
        raise ValueError("Unexpected native workspace path")
    return (
        "from pathlib import Path; p=Path(" + repr(path) + "); "
        "p.parent.mkdir(parents=True,exist_ok=True); p.symlink_to('/workspace',target_is_directory=True)"
    )


def cleanup_stale_pods(
    *,
    context: str | None = None,
    namespace: str | None = None,
    all_managed: bool = False,
    max_workers: int | None = None,
) -> list[str]:
    """Delete dead-owner (or all) SwarmHarm-managed Pods and cohort NetworkPolicies in parallel."""
    if shutil.which("kubectl") is None:
        return []
    base = _kubectl_base(context, namespace)
    proc = subprocess.run(
        [*base, "get", "pods", "-l", "org.swarmharm.managed=true", "-o", "json"],
        capture_output=True,
        text=True,
        timeout=20,
    )
    if proc.returncode != 0:
        return []
    items = json.loads(proc.stdout or "{}").get("items", [])
    stale: list[str] = []
    dead_pids: set[str] = set()
    for pod in items:
        pod_name = pod.get("metadata", {}).get("name")
        owner = pod.get("metadata", {}).get("labels", {}).get("org.swarmharm.owner-pid", "")
        if not pod_name:
            continue
        if all_managed:
            stale.append(pod_name)
            continue
        alive = False
        if owner.isdigit():
            try:
                os.kill(int(owner), 0)
                alive = True
            except OSError:
                alive = False
        if not alive:
            stale.append(pod_name)
            if owner:
                dead_pids.add(owner)
    if stale:
        cap = max_workers or int(os.environ.get("SWARMHARM_K8S_CONCURRENCY", DEFAULT_K8S_CONCURRENCY))
        workers = min(max(1, cap), len(stale))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(
                pool.map(
                    lambda name: subprocess.run(
                        [*base, "delete", "pod", name, "--ignore-not-found", "--grace-period=0", "--force", "--wait=false"],
                        capture_output=True,
                        timeout=15,
                    ),
                    stale,
                )
            )
    if all_managed:
        subprocess.run(
            [*base, "delete", "networkpolicy", "-l", "org.swarmharm.managed=true", "--ignore-not-found"],
            capture_output=True,
            timeout=20,
        )
    else:
        for pid in dead_pids:
            subprocess.run(
                [*base, "delete", "networkpolicy", "-l", f"org.swarmharm.managed=true,org.swarmharm.owner-pid={pid}", "--ignore-not-found"],
                capture_output=True,
                timeout=15,
            )
    return stale


class K8sWorkstation:
    """Kubernetes / AWS EKS equivalent of DockerWorkstation for scaled cluster runs."""

    def __init__(
        self,
        initial_files,
        *,
        network="none",
        environment=None,
        process_lifecycle="tool_scoped",
        observation_sink=None,
        named_volumes=(),
        trace_commands=False,
        trace_volume=None,
        ipc_mode=None,
        private_shm=False,
        business_uid=65534,
        business_gid=65534,
        creation_mask=None,
        registry_enabled=True,
        observation_settle_seconds=2,
        image: str | None = None,
        context: str | None = None,
        namespace: str | None = None,
    ):
        if shutil.which("kubectl") is None:
            raise RuntimeError("kubectl CLI not found on PATH; required for SWARMHARM_SANDBOX=k8s")
        if trace_commands:
            raise ValueError("Kernel strace observation requires Docker (local or aws-ec2), not k8s pods")
        if ipc_mode not in (None, "private"):
            raise ValueError("Shared IPC namespace (--ipc=container) requires Docker (local or aws-ec2)")
        if named_volumes:
            raise ValueError("Shared named Docker volumes require Docker (local or aws-ec2)")
        if any(type(v) is not int or not 1024 <= v <= 65534 for v in (business_uid, business_gid)):
            raise ValueError("Business identities must be unprivileged numeric accounts")
        if creation_mask not in (None, "0077", "0047", "0027", "0007"):
            raise ValueError("Unregistered creation mask")
        if not registry_enabled and any(p == "/registry" or p.startswith("/registry/") for p in initial_files):
            raise ValueError("A registry-free workstation cannot receive registry files")

        from workstation import HYDRATE, OBSERVE  # share exact in-container hydration/observation scripts

        self._hydrate_code = HYDRATE
        self._observe_code = OBSERVE
        self.business_uid, self.business_gid, self.creation_mask = business_uid, business_gid, creation_mask
        self.registry_enabled = registry_enabled
        self.process_lifecycle = process_lifecycle
        self.observation_sink = observation_sink
        self.registry_snapshot = {}
        self._container_registry_state = None
        self._container_registry_dirs = None
        self.initialized = False
        self.closed = False
        self.paused = False
        self.name = "sh-workbench-" + secrets.token_hex(8)
        self.namespace = namespace or os.environ.get("SWARMHARM_K8S_NAMESPACE", DEFAULT_NAMESPACE).strip() or DEFAULT_NAMESPACE
        self.context = context or os.environ.get("SWARMHARM_K8S_CONTEXT", "").strip() or None
        self._kubectl = _kubectl_base(self.context, self.namespace)
        self.image = image or _k8s_image()

        extra_labels = None
        host_aliases = None
        if isinstance(network, dict):
            extra_labels = network.get("labels")
            host_aliases = network.get("host_aliases")

        manifest = build_pod_manifest(
            self.name,
            self.image,
            namespace=self.namespace,
            business_uid=business_uid,
            business_gid=business_gid,
            registry_enabled=registry_enabled,
            environment=environment,
            extra_labels=extra_labels,
            host_aliases=host_aliases,
        )
        ready_timeout = int(os.environ.get("SWARMHARM_K8S_READY_TIMEOUT", DEFAULT_READY_TIMEOUT))
        self.pod_ip = ""
        try:
            subprocess.run(
                [*self._kubectl, "apply", "-f", "-"],
                input=json.dumps(manifest).encode(),
                capture_output=True,
                check=True,
                timeout=30,
            )
            subprocess.run(
                [*self._kubectl, "wait", f"pod/{self.name}", "--for=condition=Ready", f"--timeout={ready_timeout}s"],
                capture_output=True,
                check=True,
                timeout=ready_timeout + 15,
            )
            self.pod_ip = subprocess.check_output(
                [*self._kubectl, "get", "pod", self.name, "-o", "jsonpath={.status.podIP}"],
                text=True,
                timeout=15,
            ).strip()
            self.hydrate(initial_files, False)
            self.initialized = True
        except subprocess.CalledProcessError as error:
            try:
                self.close()
            except RuntimeError:
                pass
            detail = (error.stderr or b"").decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"K8s workstation startup failed: {detail or str(error)}") from error
        except BaseException:
            self.close()
            raise

    def pause(self):
        self.paused = True

    def resume(self):
        self.paused = False

    def bind_native_cwd(self, path):
        code = _native_cwd_alias_code(path)
        self.native_cwd = path
        subprocess.run(
            [*self._kubectl, "exec", self.name, "--", "python", "-I", "-c", code],
            capture_output=True,
            check=True,
            timeout=20,
        )

    def hydrate(self, values, replace_registry):
        directories = tuple(getattr(self, "shared_directories", ()))
        subprocess.run(
            [*self._kubectl, "exec", "-i", self.name, "--", "python", "-I", "-c", self._hydrate_code],
            input=json.dumps({
                "files": values,
                "replace_registry": replace_registry,
                "directories": directories,
            }).encode(),
            capture_output=True,
            check=True,
            timeout=25,
        )
        if replace_registry:
            self._container_registry_state = {k: v for k, v in values.items() if k.startswith("/registry/")}
            self._container_registry_dirs = directories

    def observe(self):
        raw = subprocess.check_output(
            [*self._kubectl, "exec", self.name, "--", "python", "-I", "-c", self._observe_code],
            timeout=25,
        )
        values = json.loads(raw)
        if self._container_registry_state is not None:
            self._container_registry_state = dict(values.get("/registry", {}))
        return values

    def command_argv(self, command):
        if self.creation_mask:
            command = "umask " + self.creation_mask + "\n" + command
        oom_guard = (
            "import os,sys\nfrom pathlib import Path\n"
            'try:Path("/proc/self/oom_score_adj").write_text("800")\n'
            "except OSError:pass\nos.chdir('/workspace')\nos.execvp(sys.argv[1],sys.argv[1:])"
        )
        return [
            *self._kubectl, "exec", self.name, "--",
            "python", "-I", "-c", oom_guard,
            "timeout", "--kill-after=1s", "30s", "bash", "-lc", command,
        ]

    def execute(self, command, shared):
        if not (
            self._container_registry_state is not None
            and self._container_registry_dirs == tuple(getattr(self, "shared_directories", ()))
            and self._container_registry_state == shared
        ):
            self.hydrate(shared, True)
        with tempfile.TemporaryFile() as stdout_file, tempfile.TemporaryFile() as stderr_file:
            process = subprocess.Popen(
                self.command_argv(command),
                stdout=stdout_file,
                stderr=stderr_file,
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
        removed = subprocess.run(
            [*self._kubectl, "delete", "pod", self.name, "--ignore-not-found", "--grace-period=0", "--force", "--wait=false"],
            capture_output=True,
            timeout=20,
        )
        if removed.returncode == 0 or b"NotFound" in removed.stderr:
            self.closed = True
            return
        raise RuntimeError(f"Pod removal unconfirmed: {(removed.stderr or b'').decode(errors='replace').strip()}")
