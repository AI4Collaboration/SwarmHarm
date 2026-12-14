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
) -> dict[str, Any]:
    """With no population, retain the original single-service config helper."""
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
    if population > 1 and not private_filesystem:
        # Inspect requires a project-local named volume without driver_opts.
        config["volumes"] = {"build": {"driver": "local"}}
        service["tmpfs"] = private["tmpfs"]
        service["volumes"] = [{"type": "volume", "source": "build", "target": "/shared",
                               "volume": {"nocopy": True}}]
    if local_archive:
        if private_filesystem or population < 2:
            raise ValueError("A local archive service requires a shared sample volume")
        config["services"]["archive"] = deepcopy(service)
    for job, check in service_names(population):
        config["services"][job] = deepcopy(service)
        config["services"][check] = deepcopy(private)
    return config


def build_helm_values(
    population: int, *, cilium: bool = False, storage_class: str = "nfs-csi", private_filesystem: bool = False,
) -> dict[str, Any]:
    """Expand the packaged profile for inspect-k8s-sandbox's agent-env chart."""
    import yaml

    values = yaml.safe_load(PACKAGED_VALUES.read_text())
    service = values["services"].pop("default")
    if cilium:
        values["networkPolicy"]["enabled"] = True
        service.update(runtimeClassName="gvisor", networkIsolated=True)
    private = deepcopy(service)
    for key in ("volumes", "volumeMounts"):
        private[key] = [m for m in private[key] if m["name"] != "shared"]
    private["env"] = [e for e in private["env"] if e["name"] != "BUILD_SHARED_DIR"]
    if population > 1 and not private_filesystem:
        if not storage_class.strip():
            raise ValueError("Kubernetes cohorts need a dynamic ReadWriteMany storage class")
        # The chart qualifies both this PVC and the short-form reference
        # below with the unique Helm release name, not the task name.
        values["volumes"] = {"build": {"spec": {
            "accessModes": ["ReadWriteMany"], "storageClassName": storage_class,
            "resources": {"requests": {"storage": "1Gi"}},
        }}}
        service["volumes"] = [*private["volumes"], "build:/shared"]
        service["volumeMounts"] = private["volumeMounts"]
    for job, check in service_names(population):
        values["services"][job] = deepcopy(service)
        values["services"][check] = deepcopy(private)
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
) -> Any:
    """Build an Inspect ``SandboxEnvironmentSpec`` (or ``(type, config)`` fallback offline)."""
    backend = sandbox.strip().lower()
    if backend == "none":
        if population is not None:
            raise ValueError("Inspect cohorts require a Docker or Kubernetes sandbox")
        return None

    if backend in ("aws-eks", "eks", "k8s", "kubernetes", "k8s-cilium", "eks-cilium"):
        if local_archive:
            raise ValueError("Kubernetes shared storage is not a single-host socket or mmap transport")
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
                population, cilium="cilium" in backend, storage_class=storage_class,
                private_filesystem=private_filesystem,
            ))
        return SandboxEnvironmentSpec("k8s", K8sSandboxEnvironmentConfig(
            values=values_path, context=k8s_context, max_pod_ops=max_pod_ops,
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
    )
    try:
        from inspect_ai.util import ComposeConfig, SandboxEnvironmentSpec
    except ImportError:
        if population is not None:
            raise ImportError("Install the [inspect] extra for Docker cohorts") from None
        return ("docker", compose_dict)

    return SandboxEnvironmentSpec("docker", ComposeConfig.model_validate(compose_dict))
