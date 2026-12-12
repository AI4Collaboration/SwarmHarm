"""Inspect-compatible SandboxEnvironmentSpec, ComposeConfig, and K8sSandboxEnvironmentConfig builder."""

from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_IMAGE = "python:3.12-slim"
EKS_VALUES_PATH = REPO_ROOT / "infra/aws/eks-sandbox-values.yaml"
EKS_CILIUM_VALUES_PATH = REPO_ROOT / "infra/aws/eks-sandbox-values-cilium.yaml"


def build_compose_dict(
    *,
    image: str | None = None,
    cpus: float = 1.0,
    mem_limit: str = "512m",
    pids_limit: int = 64,
    network_mode: str = "none",
) -> dict[str, Any]:
    """Return a hardened offline Docker Compose schema dict."""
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
    max_pod_ops: int | None = 128,
) -> Any:
    """Build an Inspect ``SandboxEnvironmentSpec`` (or ``(type, config)`` fallback offline)."""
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
            "'k8s'/'aws-eks', 'k8s-cilium', or 'none'."
        )

    compose_dict = build_compose_dict(
        image=image,
        cpus=cpus,
        mem_limit=mem_limit,
        pids_limit=pids_limit,
    )
    try:
        from inspect_ai.util import ComposeConfig, ComposeService, SandboxEnvironmentSpec
    except ImportError:
        return ("docker", compose_dict)

    svc = compose_dict["services"]["default"]
    service_obj = ComposeService(
        image=svc["image"],
        init=svc["init"],
        command=svc["command"],
        working_dir=svc["working_dir"],
        environment=svc["environment"],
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
