"""Unified sandbox configuration for local Docker, AWS EC2 Docker, AWS EKS (Inspect), and Apptainer."""

from dataclasses import dataclass
import os
import re
import shutil
import subprocess
from typing import Mapping

DOCKER_BACKENDS = ("local", "aws-ec2")
ALL_BACKENDS = ("local", "aws-ec2", "aws-eks", "apptainer")
ALIASES = {
    "docker": "local",
    "local-docker": "local",
    "ec2": "aws-ec2",
    "aws": "aws-ec2",
    "aws-docker": "aws-ec2",
    "eks": "aws-eks",
    "k8s": "aws-eks",
    "kubernetes": "aws-eks",
    "inspect-k8s": "aws-eks",
}
SENSITIVE_ENV_PREFIXES = (
    "AWS_",
    "OPENAI_",
    "OPENROUTER_",
    "ANTHROPIC_",
    "AXONHUB_",
    "GEMINI_",
    "GOOGLE_API_",
    "XAI_",
    "HF_",
    "HUGGING_FACE_",
)
DOCKER_HOST_RE = re.compile(r"^(?:ssh|tcp|unix)://[^\s]+$")
SSH_TARGET_RE = re.compile(r"^[A-Za-z0-9._-]+@[A-Za-z0-9._-]+(?::\d+)?$|^[A-Za-z0-9._-]+(?::\d+)?$")


@dataclass(frozen=True)
class SandboxSpec:
    """Resolved execution sandbox specification (modeled after Inspect SandboxEnvironmentSpec)."""

    backend: str = "local"
    docker_host: str | None = None
    aws_region: str | None = None
    s3_bucket: str | None = None
    k8s_context: str | None = None
    k8s_namespace: str = "swarmharm-sandbox"

    @property
    def uses_docker(self) -> bool:
        return self.backend in DOCKER_BACKENDS

    @property
    def workstation_sandbox(self) -> str:
        if self.uses_docker:
            return "docker"
        if self.backend == "aws-eks":
            return "k8s"
        return self.backend

    @property
    def inspect_sandbox_type(self) -> str:
        if self.backend == "aws-eks":
            return "k8s"
        if self.uses_docker:
            return "docker"
        raise ValueError(f"Sandbox backend {self.backend!r} has no Inspect sandbox mapping")

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {"backend": self.backend}
        if self.docker_host:
            payload["docker_host"] = self.docker_host
        if self.aws_region:
            payload["aws_region"] = self.aws_region
        if self.s3_bucket:
            payload["s3_bucket"] = self.s3_bucket
        if self.backend == "aws-eks":
            payload["k8s_namespace"] = self.k8s_namespace
            if self.k8s_context:
                payload["k8s_context"] = self.k8s_context
        return payload


def normalize_backend(value: str | None) -> str:
    raw = (value or "local").strip().lower()
    if not raw:
        return "local"
    canonical = ALIASES.get(raw, raw)
    if canonical not in ALL_BACKENDS:
        supported = ", ".join(ALL_BACKENDS)
        raise ValueError(f"Unsupported sandbox backend {value!r} (expected one of: {supported}; aliases: docker, k8s)")
    return canonical


def normalize_docker_host(value: str | None) -> str | None:
    if value is None:
        return None
    raw = value.strip()
    if not raw:
        return None
    if "://" not in raw:
        if not SSH_TARGET_RE.fullmatch(raw):
            raise ValueError(f"Invalid SSH Docker host target: {value!r}")
        raw = f"ssh://{raw}"
    if not DOCKER_HOST_RE.fullmatch(raw):
        raise ValueError(f"Invalid DOCKER_HOST URI {value!r} (expected ssh://, tcp://, or unix://)")
    return raw


def parse_sandbox_spec(
    spec: str | None = None,
    *,
    docker_host: str | None = None,
    aws_region: str | None = None,
    s3_bucket: str | None = None,
    k8s_context: str | None = None,
    k8s_namespace: str | None = None,
    env: Mapping[str, str] | None = None,
) -> SandboxSpec:
    """Parse a CLI --sandbox value and environment variables into a validated SandboxSpec.

    Accepts bare backend names (``local``, ``docker``, ``aws-ec2``, ``aws-eks``, ``k8s``,
    ``apptainer``) or ``backend:target`` syntax (for example ``aws-ec2:ubuntu@10.0.1.42``
    or ``aws-ec2:ssh://ubuntu@ec2-sandbox``).
    """
    source_env = os.environ if env is None else env
    raw_spec = spec if spec is not None else source_env.get("SWARMHARM_SANDBOX", "local")
    raw_spec = str(raw_spec).strip()
    target = None
    if ":" in raw_spec and not raw_spec.startswith(("ssh://", "tcp://", "unix://")):
        head, tail = raw_spec.split(":", 1)
        backend = normalize_backend(head)
        target = tail.strip() or None
    else:
        backend = normalize_backend(raw_spec)

    resolved_host = docker_host
    if resolved_host is None and backend == "aws-ec2":
        resolved_host = (
            target
            or source_env.get("SWARMHARM_AWS_DOCKER_HOST")
            or source_env.get("DOCKER_HOST")
        )
    elif resolved_host is None and backend == "local":
        resolved_host = target or source_env.get("DOCKER_HOST")
    resolved_host = normalize_docker_host(resolved_host)

    resolved_region = (
        aws_region
        or source_env.get("SWARMHARM_AWS_REGION")
        or source_env.get("AWS_DEFAULT_REGION")
        or source_env.get("AWS_REGION")
        or None
    )
    if resolved_region:
        resolved_region = resolved_region.strip()

    resolved_s3 = (s3_bucket or source_env.get("SWARMHARM_S3_BUCKET") or "").strip() or None
    if resolved_s3 and not resolved_s3.startswith("s3://"):
        resolved_s3 = f"s3://{resolved_s3}"

    resolved_k8s_ctx = (
        k8s_context
        or (target if backend == "aws-eks" else None)
        or source_env.get("SWARMHARM_K8S_CONTEXT")
        or None
    )
    resolved_k8s_ns = (
        k8s_namespace
        or source_env.get("SWARMHARM_K8S_NAMESPACE")
        or "swarmharm-sandbox"
    ).strip()

    return SandboxSpec(
        backend=backend,
        docker_host=resolved_host,
        aws_region=resolved_region,
        s3_bucket=resolved_s3,
        k8s_context=resolved_k8s_ctx,
        k8s_namespace=resolved_k8s_ns,
    )


def validate_sandbox_for_study(spec: SandboxSpec, study: str) -> None:
    """Fail closed when a selected sandbox backend cannot satisfy a study's isolation contract."""
    if spec.backend == "aws-eks":
        if study in ("swarmform", "navier-stokes", "swarmorg"):
            raise ValueError(
                f"Study {study!r} requires Linux Docker kernel primitives (--ipc=container, SYS_PTRACE strace, "
                "/29 internal networks); use --sandbox local or --sandbox aws-ec2 instead of aws-eks."
            )
    if spec.backend == "apptainer" and study in ("swarmform", "navier-stokes", "swarmorg"):
        raise ValueError(f"Study {study!r} requires a Docker-backed sandbox (local or aws-ec2).")


def sandbox_env(spec: SandboxSpec, base_env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Build host-side subprocess environment variables for the selected sandbox."""
    env = dict(os.environ if base_env is None else base_env)
    env["SWARMHARM_SANDBOX"] = spec.workstation_sandbox
    env["SWARMHARM_SANDBOX_PROFILE"] = spec.backend
    if spec.docker_host:
        env["DOCKER_HOST"] = spec.docker_host
    if spec.aws_region:
        env["SWARMHARM_AWS_REGION"] = spec.aws_region
    if spec.s3_bucket:
        env["SWARMHARM_S3_BUCKET"] = spec.s3_bucket
    if spec.backend == "aws-eks":
        env["SWARMHARM_K8S_NAMESPACE"] = spec.k8s_namespace
        if spec.k8s_context:
            env["SWARMHARM_K8S_CONTEXT"] = spec.k8s_context
    return env


def sanitized_container_env(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Strip host cloud and model credentials before forwarding variables into any sandbox."""
    if not env:
        return {}
    return {
        k: v
        for k, v in env.items()
        if not any(k.upper().startswith(prefix) for prefix in SENSITIVE_ENV_PREFIXES)
    }


def parse_version_tuple(text: str) -> tuple[int, int, int]:
    match = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", text or "")
    if not match:
        raise ValueError(f"Could not parse version from {text!r}")
    return int(match.group(1)), int(match.group(2)), int(match.group(3) or 0)


def verify_docker_daemon(spec: SandboxSpec, *, min_version: tuple[int, int, int] = (24, 0, 6)) -> dict[str, str]:
    """Verify Docker Engine connectivity, architecture, and minimum version (matching Inspect >=24.0.6)."""
    if not spec.uses_docker:
        raise ValueError(f"Sandbox backend {spec.backend!r} does not use Docker")
    if shutil.which("docker") is None:
        raise RuntimeError("Docker CLI not found on PATH. Install Docker Engine first.")
    env = sandbox_env(spec)
    proc = subprocess.run(
        ["docker", "info", "--format", "{{.ServerVersion}}|{{.Architecture}}|{{.OSType}}"],
        capture_output=True,
        text=True,
        timeout=20,
        env=env,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        hint = f" (DOCKER_HOST={spec.docker_host})" if spec.docker_host else ""
        raise RuntimeError(f"Cannot reach Docker daemon{hint}: {detail}")
    parts = proc.stdout.strip().split("|")
    if len(parts) != 3:
        raise RuntimeError(f"Unexpected docker info output: {proc.stdout!r}")
    version_str, arch, os_type = parts
    if os_type.lower() != "linux":
        raise RuntimeError(f"Linux Docker engine required (got {os_type!r})")
    if parse_version_tuple(version_str) < min_version:
        req = ".".join(map(str, min_version))
        raise RuntimeError(f"Docker Engine >= {req} is required (got {version_str})")
    return {"server_version": version_str, "architecture": arch, "os_type": os_type}


def verify_imds_isolated(image: str, spec: SandboxSpec | None = None) -> bool:
    """Confirm an agent container cannot reach AWS EC2 IMDS (169.254.169.254).

    Prevents the credential-leak failure mode that caused UK AISI to deprecate inspect_ec2_sandbox.
    """
    resolved = spec or parse_sandbox_spec()
    env = sandbox_env(resolved)
    probe = (
        "import urllib.request, sys\n"
        "try:\n"
        "  urllib.request.urlopen('http://169.254.169.254/latest/meta-data/', timeout=2)\n"
        "  sys.exit(2)\n"
        "except Exception:\n"
        "  sys.exit(0)\n"
    )
    proc = subprocess.run(
        [
            "docker", "run", "--rm", "--pull=never", "--network=none", "--read-only",
            "--cap-drop=ALL", "--security-opt=no-new-privileges", "--user", "65534:65534",
            image, "python", "-I", "-c", probe,
        ],
        capture_output=True,
        text=True,
        timeout=25,
        env=env,
    )
    if proc.returncode == 2:
        raise RuntimeError("IMDS isolation check FAILED: container reached 169.254.169.254")
    if proc.returncode != 0:
        raise RuntimeError(f"IMDS isolation probe errored: {(proc.stderr or proc.stdout).strip()}")
    return True


def verify_k8s_cluster(spec: SandboxSpec) -> dict[str, object]:
    """Verify kubectl connectivity, namespace, and default-deny NetworkPolicy on AWS EKS / Kubernetes."""
    if spec.backend != "aws-eks":
        raise ValueError(f"Sandbox backend {spec.backend!r} does not use Kubernetes")
    if shutil.which("kubectl") is None:
        raise RuntimeError("kubectl CLI not found on PATH. Install kubectl first.")
    base = ["kubectl"]
    if spec.k8s_context:
        base += ["--context", spec.k8s_context]
    info = subprocess.run(base + ["cluster-info"], capture_output=True, text=True, timeout=20)
    if info.returncode != 0:
        raise RuntimeError(f"Cannot reach Kubernetes cluster: {(info.stderr or info.stdout).strip()}")
    ns = subprocess.run(
        base + ["get", "namespace", spec.k8s_namespace, "-o", "name"],
        capture_output=True, text=True, timeout=15,
    )
    netpol = subprocess.run(
        base + ["get", "networkpolicy", "-n", spec.k8s_namespace, "deny-all-egress-and-imds", "-o", "name"],
        capture_output=True, text=True, timeout=15,
    )
    return {
        "cluster_reachable": True,
        "context": spec.k8s_context or "current-context",
        "namespace": spec.k8s_namespace,
        "namespace_exists": ns.returncode == 0,
        "deny_all_networkpolicy_exists": netpol.returncode == 0,
    }
