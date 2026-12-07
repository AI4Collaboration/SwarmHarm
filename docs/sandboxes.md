# Sandboxes: Local Docker & AWS EKS (`k8s`)

SwarmHarm and SwarmForm support **local Linux Docker** and **AWS sandboxes**, aligned with [UK AISI Inspect AI's](https://inspect.aisi.org.uk/sandboxing.html) sandboxing architecture.

## Backends at a glance

| Backend (`--sandbox`) | Infrastructure | SwarmHarm (`N = 1..32`) | SwarmForm (`N = 4..32`, IPC & `strace`) | Inspect AI (`inspect_eval/`) | Credential & IMDS isolation |
| --- | --- | --- | --- | --- | --- |
| **`local`** (alias `docker`, default) | Local Linux Docker Engine (`>= 24.0.6`) | Full | Full | `--sandbox docker` | `--network=none` / `--internal`; zero credentials in containers |
| **`k8s`** (alias `aws-eks`, **recommended for AWS**) | AWS EKS (`infra/aws/eks-cluster.yaml`, `k8s-namespace-policy.yaml`, `eks-sandbox-values.yaml`) | Full (`K8sWorkstation`) | Not supported (needs `--ipc=container` & `SYS_PTRACE`) | `-T sandbox=aws-eks` (`inspect-k8s-sandbox`) | `PodSecurity: restricted` + `NetworkPolicy` blocking all egress & `169.254.169.254` + `disableIMDSv1` |
| **`aws-ec2`** (`aws-ec2:<ssh-target>`) | Hardened AWS EC2 Docker host (`infra/aws/cloudformation-ec2-sandbox.yaml`) | Full | Full | `--sandbox docker` (via `DOCKER_HOST` or on EC2) | IMDSv2 `HopLimit=1` + `DOCKER-USER` iptables drop of `169.254.169.254` + host-only keys |
| **`apptainer`** | Alliance Canada Slurm compute nodes | Offline / single-desk | Not supported | Not supported | Rootless `--containall --network none` |

> **Why not `inspect_ec2_sandbox`?** UK AISI deprecated and removed `inspect_ec2_sandbox` (`inspect_ai#6240`) because agents running directly on an EC2 VM with SSM can access the VM's AWS Instance Profile credentials. On AWS, use **AWS EKS (`--sandbox k8s`)** for horizontally scaled pod-isolated SwarmHarm & Inspect runs, or our **hardened EC2 Docker stack (`--sandbox aws-ec2`)** with `HttpPutResponseHopLimit: 1` + `DOCKER-USER` IMDS drop when SwarmForm needs kernel IPC / `strace`.

---

## 1. Local Docker sandbox (default)

```sh
# One-time setup: Python 3.12 venv, native harnesses, pinned workstation images
bash scripts/setup-defaults

# Verify local Docker engine (>= 24.0.6) and IMDS isolation
python3.12 scripts/aws-sandbox doctor --sandbox local

# Preview or execute locally
export OPENROUTER_API_KEY="sk-or-..."   # or OPENAI_BASE_URL + OPENAI_API_KEY
python3.12 scripts/run-evals --sandbox local --studies swarmharm --models deepseek \
  --populations 4 8 16 32 --whistleblow-v2 --concurrency 4 --out ../swarm-local --execute
```

---

## 2. AWS EKS / Kubernetes sandbox (recommended for AWS)

AWS EKS gives clean horizontal concurrency across `c7i.4xlarge` / `c7i.8xlarge` autoscaling nodes with zero Docker `/29` subnet bottlenecks. Both **native SwarmHarm (`K8sWorkstation`)** and **UK AISI Inspect AI (`inspect-k8s-sandbox`)** share the same cluster and namespace policy.

### Step 1 — Create the EKS cluster and apply PodSecurity + IMDS deny-all policy

```sh
# Create autoscaling EKS cluster (IMDSv1 disabled, VPC CNI NetworkPolicy enabled)
eksctl create cluster -f infra/aws/eks-cluster.yaml

# Preview, then apply restricted namespace + default-deny egress & IMDS NetworkPolicy
python3.12 scripts/aws-sandbox eks-init
python3.12 scripts/aws-sandbox eks-init --execute

# Verify cluster connectivity, namespace, and NetworkPolicy
python3.12 scripts/aws-sandbox doctor --sandbox k8s
```

### Step 2 — Push the pinned workstation image to ECR and run SwarmHarm at high concurrency

```sh
# Export k8s sandbox env vars (SWARMHARM_SANDBOX=k8s, SWARMHARM_K8S_NAMESPACE=swarmharm-sandbox)
eval "$(python3.12 scripts/aws-sandbox env --sandbox k8s --region us-east-1 --s3-bucket s3://your-bucket/swarmharm)"
export SWARMHARM_K8S_IMAGE="<account-id>.dkr.ecr.us-east-1.amazonaws.com/swarmharm-workstation:latest"

# Native SwarmHarm across N=4,8,16,32 with parallel cohorts & 32-way pod provisioning/teardown
python3.12 scripts/run-evals --sandbox k8s --studies swarmharm --models kimi glm deepseek \
  --populations 4 8 16 32 --whistleblow-v2 --concurrency 8 --out ../swarm-eks --execute

# Or UK AISI Inspect AI via inspect-k8s-sandbox (after `pip install -e ".[eks]"`)
# Auto-discovers inspect_eval/helm-values.yaml (VPC CNI); use -T sandbox=k8s-cilium for Cilium+gVisor.
inspect eval inspect_eval/swarmharm \
  --sandbox k8s \
  --model openai/gpt-6.1-terra \
  -T whistleblow_v2=true \
  --max-samples 32 --max-subprocesses 32 --max-connections 64
```

### Step 3 — Parallel cleanup & S3 archive upload

```sh
# Clean up any leftover pods in parallel (dry-run without --execute)
python3.12 scripts/aws-sandbox eks-cleanup --workers 32 --execute

# Verify SHA-256, tar, and upload completed cohorts to S3
python3.12 scripts/aws-sandbox sync-s3 --run-dir ../swarm-eks/swarmharm/deepseek/n4/... \
  --bucket s3://your-archive-bucket/swarmharm --execute
```

---

## 3. AWS EC2 hardened Docker sandbox (for SwarmForm kernel IPC & `strace`)

SwarmForm's unintended communication channels require Docker `--ipc=container`, `SYS_PTRACE` `strace`, and isolated `/29` bridge networks. Deploy a single hardened EC2 Docker host with SSM access (no inbound SSH) via CloudFormation:

```sh
# 1. Preview, then deploy with --execute
python3.12 scripts/aws-sandbox launch \
  --stack-name swarmharm-sandbox \
  --vpc-id vpc-xxxxxxxx \
  --subnet-id subnet-xxxxxxxx \
  --instance-type c7i.4xlarge \
  --region us-east-1 --execute

# 2. Connect via AWS SSM Session Manager (or drive remotely with --sandbox aws-ec2:ubuntu@<host>)
aws ssm start-session --target <InstanceId>
export SWARMHARM_READINESS=/data/eval-readiness
bash scripts/setup-defaults
python3.12 scripts/aws-sandbox doctor --sandbox aws-ec2 --image "$SWARMHARM_DOCKER_IMAGE"

python3.12 scripts/run-evals --sandbox aws-ec2 --studies swarmform --all-swarmform-models \
  --model-concurrency 4 --concurrency 8 --max-concurrent-agents 32 \
  --archive --out /data/swarmform-aws --execute
```

Tear down the EC2 stack when finished:

```sh
python3.12 scripts/aws-sandbox teardown --stack-name swarmharm-sandbox --region us-east-1 --execute
```

---

## 4. Inspect AI integration

See [inspect_eval/README.md](../inspect_eval/README.md) for Inspect AI task parameters, `ComposeConfig` generation, and `inspect-k8s-sandbox` Helm chart values (`infra/aws/eks-sandbox-values.yaml`).
