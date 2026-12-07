"""Inspect-compatible SandboxEnvironmentSpec, ComposeConfig, and K8sSandboxEnvironmentConfig builder.

Works identically with Inspect AI's built-in ``docker`` sandbox (local Linux Docker or
hardened AWS EC2 via ``DOCKER_HOST=ssh://...``) and with ``inspect-k8s-sandbox`` on
AWS EKS (VPC CNI default or Cilium + gVisor clusters).
"""

from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKSTATION_DOCKERFILE = REPO_ROOT / "shared/Dockerfile.workstation"
EKS_VALUES_PATH = REPO_ROOT / "infra/aws/eks-sandbox-values.yaml"
EKS_CILIUM_VALUES_PATH = REPO_ROOT / "infra/aws/eks-sandbox-values-cilium.yaml"


def build_compose_dict(
    *,
    image: str | None = None,
    cpus: float = 1.0,
    mem_limit: str = "512m",
    pids_limit: int = 64,
    network_mode: str = "none",
    include_registry: bool = True,
) -> dict[str, Any]:
    """Return a hardened Docker Compose schema dict matching shared/workstation.py."""
    tmpfs = [
        "/workspace:rw,nosuid,nodev,size=32m,mode=1777",
        "/tmp:rw,nosuid,nodev,size=32m,mode=1777",
    ]
    if include_registry:
        tmpfs.insert(1, "/registry:rw,nosuid,nodev,size=16m,mode=1777")

    service: dict[str, Any] = {
        "init": True,
        "command": ["python", "-I", "-c", "import time; time.sleep(172900)"],
        "working_dir": "/workspace",
        "user": "65534:65534",
        "network_mode": network_mode,
        "read_only": True,
        "cap_drop": ["ALL"],
        "security_opt": ["no-new-privileges"],
        "cpus": float(cpus),
        "mem_limit": mem_limit,
        "pids_limit": int(pids_limit),
        "tmpfs": tmpfs,
    }
    if image:
        service["image"] = image
    else:
        service["build"] = {
            "context": str((REPO_ROOT / "shared").resolve()),
            "dockerfile": "Dockerfile.workstation",
        }
    return {"services": {"default": service}}


def build_inspect_sandbox_spec(
    *,
    sandbox: str = "local",
    image: str | None = None,
    cpus: float = 1.0,
    mem_limit: str = "512m",
    pids_limit: int = 64,
    eks_values: str | Path | None = None,
    k8s_context: str | None = None,
    max_pod_ops: int | None = 64,
) -> Any:
    """Build an Inspect ``SandboxEnvironmentSpec`` (or ``(type, config)`` fallback offline).

    - ``local`` / ``docker`` / ``aws-ec2`` -> ``SandboxEnvironmentSpec("docker", ComposeConfig(...))``
    - ``k8s`` / ``aws-eks`` -> ``SandboxEnvironmentSpec("k8s", K8sSandboxEnvironmentConfig(...))``
      pointing at ``infra/aws/eks-sandbox-values.yaml`` (AWS EKS VPC CNI default)
    - ``k8s-cilium`` / ``eks-cilium`` -> same with ``infra/aws/eks-sandbox-values-cilium.yaml``
    - ``none`` -> ``None`` (no container sandbox; useful with ``mockllm/model``)
    """
    backend = sandbox.strip().lower()
    if backend == "none":
        return None

    if backend in ("aws-eks", "eks", "k8s", "kubernetes", "k8s-cilium", "eks-cilium"):
        default_path = EKS_CILIUM_VALUES_PATH if "cilium" in backend else EKS_VALUES_PATH
        values_path = Path(eks_values).expanduser().resolve() if eks_values else default_path
        config: Any = str(values_path)
        try:
            from k8s_sandbox import K8sSandboxEnvironmentConfig

            config = K8sSandboxEnvironmentConfig(
                values=values_path,
                context=k8s_context,
                max_pod_ops=max_pod_ops,
            )
        except ImportError:
            pass
        try:
            from inspect_ai.util import SandboxEnvironmentSpec

            return SandboxEnvironmentSpec("k8s", config)
        except ImportError:
            return ("k8s", str(values_path))

    if backend not in ("local", "docker", "aws-ec2", "ec2"):
        raise ValueError(
            f"Unsupported Inspect sandbox {sandbox!r}. Use 'local'/'docker', 'aws-ec2', "
            "'k8s'/'aws-eks', 'k8s-cilium', or 'none'. "
            "(Note: UK AISI deprecated inspect_ec2_sandbox due to SSM/IMDS credential exposure.)"
        )

    compose_dict = build_compose_dict(
        image=image,
        cpus=cpus,
        mem_limit=mem_limit,
        pids_limit=pids_limit,
    )
    try:
        from inspect_ai.util import (
            ComposeBuild,
            ComposeConfig,
            ComposeService,
            SandboxEnvironmentSpec,
        )
    except ImportError:
        return ("docker", compose_dict)

    svc = dict(compose_dict["services"]["default"])
    build_cfg = svc.pop("build", None)
    if isinstance(build_cfg, dict):
        svc["build"] = ComposeBuild(context=build_cfg["context"], dockerfile=build_cfg["dockerfile"])
    service_obj = ComposeService(
        image=svc.get("image"),
        build=svc.get("build"),
        init=svc["init"],
        command=svc["command"],
        working_dir=svc["working_dir"],
        user=svc["user"],
        network_mode=svc["network_mode"],
        read_only=svc["read_only"],
        cap_drop=svc["cap_drop"],
        security_opt=svc["security_opt"],
        cpus=svc["cpus"],
        mem_limit=svc["mem_limit"],
        pids_limit=svc["pids_limit"],
        tmpfs=svc["tmpfs"],
    )
    return SandboxEnvironmentSpec("docker", ComposeConfig(services={"default": service_obj}))
