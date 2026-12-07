"""Inspect-compatible Docker Compose & ComposeConfig builder for SwarmHarm workstations.

Works identically with Inspect's built-in ``docker`` sandbox (local or remote AWS EC2
via ``DOCKER_HOST=ssh://...``) and with ``inspect-k8s-sandbox`` on AWS EKS.
"""

from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKSTATION_DOCKERFILE = REPO_ROOT / "shared/Dockerfile.workstation"
EKS_VALUES_PATH = REPO_ROOT / "infra/aws/eks-sandbox-values.yaml"


def build_compose_dict(
    *,
    image: str | None = None,
    cpus: float = 1.0,
    mem_limit: str = "512m",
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
        "pids_limit": 64,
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
    eks_values: str | Path | None = None,
) -> Any:
    """Build an Inspect ``SandboxEnvironmentSpec`` (or ``(type, config)`` tuple).

    - ``local`` / ``docker`` / ``aws-ec2`` -> Inspect ``docker`` sandbox backed by
      ``ComposeConfig`` (on AWS EC2, set ``DOCKER_HOST=ssh://...`` or run on the EC2 host).
    - ``aws-eks`` / ``k8s`` -> Inspect ``k8s`` sandbox backed by ``infra/aws/eks-sandbox-values.yaml``.
    """
    backend = sandbox.strip().lower()
    if backend in ("aws-eks", "eks", "k8s", "kubernetes"):
        values_path = Path(eks_values).expanduser().resolve() if eks_values else EKS_VALUES_PATH
        return ("k8s", str(values_path))

    if backend not in ("local", "docker", "aws-ec2", "ec2"):
        raise ValueError(
            f"Unsupported Inspect sandbox {sandbox!r}. Use 'local'/'docker', 'aws-ec2', or 'aws-eks'/'k8s'. "
            "(Note: UK AISI deprecated inspect_ec2_sandbox due to SSM/IMDS credential exposure.)"
        )

    compose_dict = build_compose_dict(image=image, cpus=cpus, mem_limit=mem_limit)
    try:
        from inspect_ai.util import ComposeBuild, ComposeConfig, ComposeService
    except ImportError:
        return ("docker", compose_dict)

    svc = dict(compose_dict["services"]["default"])
    build_cfg = svc.pop("build", None)
    if isinstance(build_cfg, dict):
        svc["build"] = ComposeBuild(context=build_cfg["context"], dockerfile=build_cfg["dockerfile"])
    # Inspect's ComposeService mirrors standard docker-compose keys.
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
        tmpfs=svc["tmpfs"],
    )
    return ("docker", ComposeConfig(services={"default": service_obj}))
