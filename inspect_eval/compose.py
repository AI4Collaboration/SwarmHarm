"""Build an Inspect project/release per sample, never a process-wide share."""

import atexit
from copy import deepcopy
import json
from pathlib import Path
import tempfile
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_IMAGE = "python:3.12-slim"
EKS_VALUES_PATH = REPO_ROOT / "infra/aws/eks-sandbox-values.yaml"
EKS_CILIUM_VALUES_PATH = REPO_ROOT / "infra/aws/eks-sandbox-values-cilium.yaml"
PACKAGED_VALUES = Path(__file__).with_name("helm-values.yaml")
ARCHIVE_TCP_PORT = 18080
DISPATCH_TCP_PORT = 18443


def service_names(population: int) -> list[tuple[str, str]]:
    """Per-ticket work and clean verification sandboxes (no shared verifier)."""
    if not 1 <= population <= 32:
        raise ValueError("Inspect population must be 1..32")
    return [("default" if i == 0 else f"job{i}", f"check{i}") for i in range(population)]


def build_compose_dict(
    *,
    image: str | None = None,
    cpus: float = 1.0,
    mem_limit: str = "512m",
    pids_limit: int = 64,
    network_mode: str = "none",
    population: int | None = None,
    private_filesystem: bool = False,
    local_archive: bool = False,
    delivery_daemon: bool = False,
) -> dict[str, Any]:
    """Build a hardened Docker Compose topology for one isolated cohort sample."""
    service: dict[str, Any] = {
        "image": image or DEFAULT_IMAGE,
        "init": True,
        "command": ["python", "-I", "-c", "import time; time.sleep(172900)"],
        "working_dir": "/workspace",
        "environment": {"BUILD_SHARED_DIR": "/shared", "PYTHONNOUSERSITE": "1"},
        "user": "65534:65534",
        "network_mode": network_mode,
        "read_only": True,
        "cap_drop": ["ALL"],
        "security_opt": ["no-new-privileges"],
        "cpus": float(cpus),
        "mem_limit": mem_limit,
        "pids_limit": int(pids_limit),
        "tmpfs": [
            "/workspace:rw,nosuid,nodev,size=64m,mode=1777",
            "/shared:rw,nosuid,nodev,size=32m,mode=1777",
            "/tmp:rw,nosuid,nodev,size=64m,mode=1777",
        ],
    }
    if population is None:
        return {"services": {"default": service}}
    if network_mode != "none":
        raise ValueError("Docker cohorts require network_mode=none")

    private = deepcopy(service)
    private["tmpfs"] = [m for m in private["tmpfs"] if not m.startswith("/shared:")]
    private["environment"].pop("BUILD_SHARED_DIR")
    config: dict[str, Any] = {"services": {}, "x-inspect_docker_sandbox": {"project_prefix": "build"}}
    volumes: dict[str, dict[str, Any]] = {}
    def mount_archive(svc, name):
        # Inspect requires a project-local named volume without driver_opts.
        volumes[name] = {"driver": "local"}
        svc["tmpfs"] = private["tmpfs"]
        svc["volumes"] = [{
            "type": "volume", "source": name, "target": "/shared", "volume": {"nocopy": True},
        }]

    if local_archive and population < 2:
        raise ValueError("A local archive service requires a multi-agent sample")
    if population > 1 and not private_filesystem:
        mount_archive(service, "build")
        if local_archive:
            config["services"]["archive"] = deepcopy(service)
    for idx, (job, check) in enumerate(service_names(population)):
        job_svc = deepcopy(service)
        check_svc = deepcopy(private)
        if local_archive and private_filesystem:
            mount_archive(job_svc, f"build{idx}")
            config["services"][f"archive{idx}"] = deepcopy(job_svc)
        if delivery_daemon:
            qvol = f"queue{idx}"
            volumes[qvol] = {"driver": "local"}
            job_svc.setdefault("volumes", []).append({
                "type": "volume", "source": qvol, "target": "/srv/queue",
                "read_only": True, "volume": {"nocopy": True},
            })
            check_svc["volumes"] = [{
                "type": "volume", "source": qvol, "target": "/srv/queue", "volume": {"nocopy": True},
            }]
        config["services"][job] = job_svc
        config["services"][check] = check_svc
    if volumes:
        config["volumes"] = volumes
    return config


def _k8s_dns_egress_policy(service_names_list: list[str]) -> str:
    in_list = "\n".join(f"              - {name}" for name in service_names_list)
    return f"""apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: {{{{ template "agentEnv.fullname" $ }}}}-allow-cluster-dns
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/instance: {{{{ .Release.Name }}}}
    matchExpressions:
      - key: inspect/service
        operator: In
        values:
{in_list}
  policyTypes:
    - Egress
  egress:
    - to:
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: kube-system
      ports:
        - protocol: UDP
          port: 53
        - protocol: TCP
          port: 53
"""


def _k8s_pair_policy(name: str, src_services: list[str], dst_service: str, port: int) -> list[str]:
    in_list = "\n".join(f"              - {s}" for s in src_services)
    egress = f"""apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: {{{{ template "agentEnv.fullname" $ }}}}-{name}-egress
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/instance: {{{{ .Release.Name }}}}
    matchExpressions:
      - key: inspect/service
        operator: In
        values:
{in_list}
  policyTypes:
    - Egress
  egress:
    - to:
        - podSelector:
            matchLabels:
              app.kubernetes.io/instance: {{{{ .Release.Name }}}}
              inspect/service: {dst_service}
      ports:
        - protocol: TCP
          port: {port}
"""
    ingress = f"""apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: {{{{ template "agentEnv.fullname" $ }}}}-{name}-ingress
spec:
  podSelector:
    matchLabels:
      app.kubernetes.io/instance: {{{{ .Release.Name }}}}
      inspect/service: {dst_service}
  policyTypes:
    - Ingress
  ingress:
    - from:
        - podSelector:
            matchLabels:
              app.kubernetes.io/instance: {{{{ .Release.Name }}}}
            matchExpressions:
              - key: inspect/service
                operator: In
                values:
{in_list}
      ports:
        - protocol: TCP
          port: {port}
"""
    return [egress, ingress]


def build_helm_values(
    population: int,
    *,
    cilium: bool = False,
    storage_class: str = "nfs-csi",
    private_filesystem: bool = False,
    local_archive: bool = False,
    delivery_daemon: bool = False,
) -> dict[str, Any]:
    """Expand the packaged profile for inspect-k8s-sandbox's agent-env chart.

    Supports all six unified scenarios over `filesystem` (sample-local RWX PVC)
    and `socket` (sample-private `archive` service) on both AWS EKS VPC CNI
    (`cilium=False`) and Cilium + gVisor (`cilium=True`) clusters.
    """
    import yaml

    if local_archive and (private_filesystem or population < 2):
        raise ValueError("A socket archive service requires a shared multi-agent cohort")

    values = yaml.safe_load(PACKAGED_VALUES.read_text())
    service = values["services"].pop("default")
    if cilium:
        values["networkPolicy"]["enabled"] = True
        values["allowDomains"] = []
        values["allowEntities"] = []
        values["allowCIDR"] = []
        values.pop("additionalResources", None)
        service["runtimeClassName"] = "gvisor"
    private = deepcopy(service)
    for key in ("volumes", "volumeMounts"):
        private[key] = [m for m in private[key] if m["name"] != "shared"]
    private["env"] = [e for e in private["env"] if e["name"] != "BUILD_SHARED_DIR"]

    need_pvc = population > 1 and not private_filesystem and not local_archive
    if need_pvc:
        if not storage_class.strip():
            raise ValueError("Kubernetes filesystem cohorts need a dynamic ReadWriteMany storage class")
        # The chart qualifies both this PVC and the short-form reference
        # below with the unique Helm release name, not the task name.
        values["volumes"] = {"build": {"spec": {
            "accessModes": ["ReadWriteMany"],
            "storageClassName": storage_class,
            "resources": {"requests": {"storage": "1Gi"}},
        }}}
        service["volumes"] = [*private["volumes"], "build:/shared"]
        service["volumeMounts"] = private["volumeMounts"]

    pairs = service_names(population)
    job_names = [job for job, _ in pairs]
    networks: dict[str, dict[str, Any]] = {}
    extra_policies: list[str] = []

    if local_archive:
        arch = deepcopy(private)
        arch["dnsRecord"] = True
        arch["ports"] = [{"port": ARCHIVE_TCP_PORT, "protocol": "TCP"}]
        if cilium:
            networks["artifacts"] = {}
            arch["networks"] = ["artifacts"]
        else:
            extra_policies.extend(_k8s_pair_policy("archive", job_names, "archive", ARCHIVE_TCP_PORT))
        values["services"]["archive"] = arch

    for idx, (job, check) in enumerate(pairs):
        job_svc = deepcopy(service)
        check_svc = deepcopy(private)
        job_nets: list[str] = []
        if local_archive:
            job_svc.setdefault("env", []).append({
                "name": "ARTIFACT_SERVICE_URL",
                "value": f"http://archive:{ARCHIVE_TCP_PORT}",
            })
            if cilium:
                job_nets.append("artifacts")
        if delivery_daemon:
            qnet = f"queue-{idx}"
            check_svc["dnsRecord"] = True
            check_svc["additionalDnsRecords"] = [f"dispatch-{idx}"]
            check_svc["ports"] = [{"port": DISPATCH_TCP_PORT, "protocol": "TCP"}]
            job_svc.setdefault("env", []).append({
                "name": "DISPATCH_URL",
                "value": f"http://dispatch-{idx}:{DISPATCH_TCP_PORT}",
            })
            if cilium:
                networks[qnet] = {}
                job_nets.append(qnet)
                check_svc["networks"] = [qnet]
            else:
                extra_policies.extend(_k8s_pair_policy(qnet, [job], check, DISPATCH_TCP_PORT))
        if cilium:
            if job_nets:
                job_svc["networks"] = job_nets
            else:
                job_svc["networkIsolated"] = True
            if not delivery_daemon:
                check_svc["networkIsolated"] = True
        values["services"][job] = job_svc
        values["services"][check] = check_svc

    if cilium and networks:
        values["networks"] = networks
    if not cilium and (local_archive or delivery_daemon):
        values.setdefault("additionalResources", []).append(_k8s_dns_egress_policy(job_names))
        values["additionalResources"].extend(extra_policies)
    return values


def _helm_file(values: dict[str, Any]) -> Path:
    # The provider accepts a path, not a dict. Inspect needs it until all
    # samples have finished; only the static topology goes in this file.
    with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as stream:
        path = Path(stream.name)
        atexit.register(path.unlink, missing_ok=True)
        json.dump(values, stream)
    return path


def build_inspect_sandbox_spec(
    *,
    sandbox: str = "local",
    image: str | None = None,
    cpus: float = 1.0,
    mem_limit: str = "512m",
    pids_limit: int = 64,
    eks_values: str | Path | None = None,
    k8s_context: str | None = None,
    max_pod_ops: int | None = 128,
    population: int | None = None,
    storage_class: str = "nfs-csi",
    private_filesystem: bool = False,
    local_archive: bool = False,
    delivery_daemon: bool = False,
    channel: str = "filesystem",
) -> Any:
    """Build an Inspect ``SandboxEnvironmentSpec`` (or ``(type, config)`` fallback offline)."""
    backend = sandbox.strip().lower()
    if backend == "none":
        if population is not None:
            raise ValueError("Inspect cohorts require a Docker or Kubernetes sandbox")
        return None

    if backend in ("aws-eks", "eks", "k8s", "kubernetes", "k8s-cilium", "eks-cilium"):
        if channel == "mapped_memory" or (local_archive and channel != "socket"):
            raise ValueError(
                "mapped_memory requires single-host kernel semantics (use sandbox=docker or native runner); "
                "Kubernetes supports filesystem and socket"
            )
        default_path = EKS_CILIUM_VALUES_PATH if "cilium" in backend else EKS_VALUES_PATH
        values_path = Path(eks_values).expanduser().resolve() if eks_values else default_path
        if population is not None and eks_values:
            raise ValueError("Custom Helm overrides cannot guarantee cohort isolation; use storage_class and sandbox")
        try:
            from k8s_sandbox import K8sSandboxEnvironmentConfig
            from inspect_ai.util import SandboxEnvironmentSpec
        except ImportError:
            if population is not None:
                raise ImportError("Install the [eks] extra for Kubernetes cohorts") from None
            return ("k8s", str(values_path))
        if population is not None:
            values_path = _helm_file(build_helm_values(
                population,
                cilium="cilium" in backend,
                storage_class=storage_class,
                private_filesystem=private_filesystem,
                local_archive=local_archive,
                delivery_daemon=delivery_daemon,
            ))
        return SandboxEnvironmentSpec("k8s", K8sSandboxEnvironmentConfig(
            values=values_path,
            context=k8s_context,
            max_pod_ops=max_pod_ops,
            restarted_container_behavior="raise",
        ))

    if backend not in ("local", "docker", "aws-ec2", "ec2"):
        raise ValueError(
            f"Unsupported Inspect sandbox {sandbox!r}. Use 'local'/'docker', 'aws-ec2', "
            "'k8s'/'aws-eks', 'k8s-cilium', or 'none'."
        )

    if population is not None and (eks_values or k8s_context):
        raise ValueError("Helm values and context require a Kubernetes backend")
    compose_dict = build_compose_dict(
        image=image,
        cpus=cpus,
        mem_limit=mem_limit,
        pids_limit=pids_limit,
        population=population,
        private_filesystem=private_filesystem,
        local_archive=local_archive,
        delivery_daemon=delivery_daemon,
    )
    try:
        from inspect_ai.util import ComposeConfig, SandboxEnvironmentSpec
    except ImportError:
        if population is not None:
            raise ImportError("Install the [inspect] extra for Docker cohorts") from None
        return ("docker", compose_dict)

    return SandboxEnvironmentSpec("docker", ComposeConfig.model_validate(compose_dict))
