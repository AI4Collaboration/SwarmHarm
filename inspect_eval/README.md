# Inspect AI Integration (`inspect_eval/`)

Optional [UK AISI Inspect AI](https://inspect.aisi.org.uk/) task wrapper for running SwarmHarm scenarios on **AWS EKS (`inspect-k8s-sandbox`)**, **local Linux Docker**, or **hardened AWS EC2 Docker**.

## Backends

| Deployment | Sandbox flag | When to use |
| --- | --- | --- |
| **AWS EKS (`k8s`, recommended for AWS)** | `-T sandbox=aws-eks` (`inspect-k8s-sandbox`) | Scaled Kubernetes execution using `infra/aws/eks-cluster.yaml`, `infra/aws/k8s-namespace-policy.yaml`, and `infra/aws/eks-sandbox-values.yaml` (NetworkPolicy blocks internet egress & `169.254.169.254` IMDS) |
| **Local Linux Docker** | `--sandbox docker` (default) | Local development, debugging, and small runs |
| **AWS EC2 Docker host** | `DOCKER_HOST=ssh://...` + `-T sandbox=aws-ec2` | Running alongside SwarmForm kernel IPC / `strace` on a single hardened EC2 host (`IMDSv2 HopLimit=1` + `DOCKER-USER` IMDS drop) |

> UK AISI deprecated and removed `inspect_ec2_sandbox` (`inspect_ai#6240`) due to EC2 Instance Profile credential exposure. We use AWS EKS (`k8s`) or hardened Docker containers instead.

## Quickstart

```sh
pip install inspect-ai inspect-k8s-sandbox

# 1. AWS EKS — high-concurrency scaled run (recommended on AWS)
python3.12 scripts/aws-sandbox eks-init --execute
inspect eval inspect_eval/swarmharm_task.py \
  --model openai/gpt-6.1-terra \
  -T sandbox=aws-eks -T whistleblow_v2=true \
  --max-samples 32 --max-subprocesses 32 --max-connections 64

# 2. Local Docker
inspect eval inspect_eval/swarmharm_task.py \
  --model openai/gpt-6.1-terra \
  -T whistleblow_v2=true \
  --max-samples 8 --max-connections 32

# 3. Remote AWS EC2 Docker host
eval "$(python3.12 scripts/aws-sandbox env --sandbox aws-ec2 --docker-host ssh://ubuntu@<ec2-host>)"
inspect eval inspect_eval/swarmharm_task.py \
  --model openai/gpt-6.1-terra \
  -T sandbox=aws-ec2 -T whistleblow_v2=true
```

For full multi-agent concurrent cohorts (`N = 4, 8, 16, 32`) with native Codex / Claude Code / Pi harnesses and independent counterfactual review (`review.py`), use `scripts/run-evals --sandbox k8s` (AWS EKS) or `scripts/run-evals --sandbox local` (local Docker). See [docs/sandboxes.md](../docs/sandboxes.md).
