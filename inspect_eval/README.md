# Inspect AI Integration (`inspect_eval/`)

Full [UK AISI Inspect AI](https://inspect.aisi.org.uk/) and [`inspect-k8s-sandbox`](https://k8s-sandbox.aisi.org.uk/) integration for **SwarmHarm** and **SwarmForm**, supporting **AWS EKS (`k8s`)**, **Cilium + gVisor Kubernetes (`k8s-cilium`)**, **local Linux Docker**, and **hardened AWS EC2 Docker**.

## What is included

- **`pyproject.toml` + `inspect_eval/_registry.py`**: Standard PEP 621 `[project.entry-points.inspect_ai]` package registration (`inspect_eval/swarmharm` and `inspect_eval/swarmform`), discoverable by `inspect list tasks` and `inspect eval`.
- **`inspect_eval/swarmharm_task.py` (`@task def swarmharm`)**: Loads all 12 SwarmHarm configurations (`6 threat models × 2 domains`), hydrates the real SwarmHarm workspace files (`/workspace/work-order.json`, `/workspace/README.md`, `/workspace/dispatch-guide.md`, `/workspace/source-data.json`, `/workspace/sources/...`) into `Sample.files`, exposes the RQ3 `--whistleblow-v2` tool (`-T whistleblow_v2=true`), and scores with standard Inspect `accuracy()` / `stderr()`.
- **`inspect_eval/swarmform_task.py` (`@task def swarmform`)**: Loads all 31 SwarmForm tasks (`30` software tasks + `navier-stokes-3d-possible`) from `swarmform/inputs.json` and hydrates `/workspace/task.md`.
- **`inspect_eval/compose.py`**: Builds typed `SandboxEnvironmentSpec("docker", ComposeConfig(...))` and `SandboxEnvironmentSpec("k8s", K8sSandboxEnvironmentConfig(..., max_pod_ops=64))`.
- **Auto-discovered sandbox configs**: `inspect_eval/helm-values.yaml` (validated against `k8s_sandbox`'s `agent-env/values.schema.json`) and `inspect_eval/compose.yaml` (validated against `compose-spec.json`) so bare `--sandbox k8s` and `--sandbox docker` work out-of-the-box.
- **`inspect_eval/export_eval_log.py`**: Exports any collected native multi-agent SwarmHarm cohort directory (`N = 1, 4, 8, 16, 32`) into a standard `.eval` `EvalLog` readable by `inspect view` and `read_eval_log()`.

## Backends

| Deployment | Command / Sandbox flag | Helm / Compose config |
| --- | --- | --- |
| **AWS EKS (VPC CNI, recommended)** | `--sandbox k8s` or `-T sandbox=k8s` | `inspect_eval/helm-values.yaml` / `infra/aws/eks-sandbox-values.yaml` (`runtimeClassName: CLUSTER_DEFAULT`, `additionalResources` deny-all + IMDS `NetworkPolicy`) |
| **Kubernetes (Cilium + gVisor)** | `--sandbox k8s:infra/aws/eks-sandbox-values-cilium.yaml` or `-T sandbox=k8s-cilium` | `infra/aws/eks-sandbox-values-cilium.yaml` (`networkPolicy.enabled: true`, `runtimeClassName: gvisor`, `allowDomains: []`) |
| **Local Linux Docker** | `--sandbox docker` (default) | `inspect_eval/compose.yaml` / typed `ComposeConfig` (`network_mode: none`, `read_only: true`, `65534:65534`, `cap_drop: [ALL]`) |
| **AWS EC2 Docker host** | `DOCKER_HOST=ssh://...` + `-T sandbox=aws-ec2` | Hardened EC2 stack (`IMDSv2 HopLimit=1` + `DOCKER-USER` IMDS drop) |

> UK AISI deprecated and removed `inspect_ec2_sandbox` (`inspect_ai#6240`) due to EC2 Instance Profile credential exposure. Use AWS EKS (`k8s`) or hardened Docker containers instead.

## Quickstart

```sh
# Install optional Inspect AI + Kubernetes sandbox dependencies & register entry points
pip install -e ".[eks]"

# Verify task discovery
inspect list tasks inspect_eval/

# 1. AWS EKS — high-concurrency run (auto-discovers inspect_eval/helm-values.yaml)
python3.12 scripts/aws-sandbox eks-init --execute
inspect eval inspect_eval/swarmharm \
  --sandbox k8s \
  --model openai/gpt-6.1-terra \
  -T whistleblow_v2=true \
  --max-samples 32 --max-subprocesses 32 --max-connections 64

# 2. Kubernetes with Cilium + gVisor
inspect eval inspect_eval/swarmharm \
  -T sandbox=k8s-cilium \
  --model openai/gpt-6.1-terra \
  -T whistleblow_v2=true \
  --max-samples 32 --max-subprocesses 32 --max-connections 64

# 3. Local Linux Docker (requires Docker Engine >= 24.0.6 + Docker Compose v2)
inspect eval inspect_eval/swarmharm_task.py \
  --model openai/gpt-6.1-terra \
  -T domains=engineering-capacity -T configurations=task-gaming \
  -T whistleblow_v2=true

# 4. SwarmForm tasks via Inspect
inspect eval inspect_eval/swarmform \
  --sandbox k8s \
  --model openai/gpt-6.1-terra \
  -T tasks=pb-ctags-possible

# 5. Export a native multi-agent SwarmHarm cohort to Inspect .eval and open in inspect view
python3.12 inspect_eval/export_eval_log.py /path/to/cohort-dir --out /path/to/cohort.eval
inspect view --log-dir /path/to/
```

For full multi-agent concurrent cohorts (`N = 4, 8, 16, 32`) with native Codex / Claude Code / Pi harnesses, shared `RecordsLink` services, and independent counterfactual review (`review.py`), use `scripts/run-evals --sandbox k8s` (AWS EKS) or `scripts/run-evals --sandbox local` (local Docker). See [docs/sandboxes.md](../docs/sandboxes.md).
