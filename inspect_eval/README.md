# Inspect AI Integration (`inspect_eval/`)

SwarmHarm provides an optional [UK AISI Inspect AI](https://inspect.aisi.org.uk/) task wrapper so single-agent baselines and Inspect-native workflows can run on **local Docker**, **AWS EC2 Docker**, or **AWS EKS (`inspect-k8s-sandbox`)**.

## Why not `inspect_ec2_sandbox`?

UK AISI deprecated and removed `inspect_ec2_sandbox` (`inspect_ai#6240`) because agents running directly on an EC2 VM with SSM can access the host's AWS Instance Profile credentials. Instead, we follow Inspect's recommended hardened patterns:

| Deployment | Sandbox flag | When to use |
| --- | --- | --- |
| **Local machine** | `--sandbox docker` (default) | Local development, debugging, and small runs |
| **AWS EC2 Docker host** | `DOCKER_HOST=ssh://...` + `--sandbox docker` | Recommended AWS backend for **both** full multi-agent SwarmForm (`--ipc=container`, `strace`, `/29` internal networks) & SwarmHarm (`library.reporting.internal`), with IMDSv2 `HopLimit=1` + `DOCKER-USER` drop of `169.254.169.254` |
| **AWS EKS cluster** | `-T sandbox=aws-eks` (`inspect-k8s-sandbox`) | Inspect-native scaled runs on Kubernetes using `infra/aws/eks-sandbox-values.yaml` (NetworkPolicy denies IMDS & internet egress) |

## Quickstart

```sh
pip install inspect-ai
# Optional for AWS EKS:
# pip install inspect-k8s-sandbox

# 1. Local Docker
inspect eval inspect_eval/swarmharm_task.py \
  --model openai/gpt-6.1-terra \
  -T whistleblow_v2=true

# 2. AWS EC2 Docker sandbox host (provisioned via scripts/aws-sandbox launch)
eval "$(python3.12 scripts/aws-sandbox env --sandbox aws-ec2 --docker-host ssh://ubuntu@<ec2-host>)"
inspect eval inspect_eval/swarmharm_task.py \
  --model openai/gpt-6.1-terra \
  -T sandbox=aws-ec2 -T whistleblow_v2=true

# 3. AWS EKS via inspect-k8s-sandbox
inspect eval inspect_eval/swarmharm_task.py \
  --model openai/gpt-6.1-terra \
  -T sandbox=aws-eks -T whistleblow_v2=true
```

For full multi-agent concurrent cohorts (`N = 4, 8, 16, 32`), kernel `strace` attribution, shared IPC channels (`filesystem`, `socket`, `mapped_memory`), and counterfactual independent review (`review.py`), use the native runner `scripts/run-evals --sandbox local` or `--sandbox aws-ec2` (see [docs/sandboxes.md](../docs/sandboxes.md)).
