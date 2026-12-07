# Running Sandboxes: Local vs. AWS (and Inspect AI)

SwarmHarm and SwarmForm support both **local Linux Docker** and **AWS sandboxes**, following UK AISI [Inspect AI's](https://inspect.aisi.org.uk/sandboxing.html) modern sandboxing architecture.

## Recommended backends at a glance

| Backend (`--sandbox`) | Infrastructure | SwarmHarm (`N=1..32`) | SwarmForm (`N=4..32`, IPC & `strace`) | Inspect AI (`inspect_eval/`) | Credential / IMDS isolation |
| --- | --- | --- | --- | --- | --- |
| **`local`** (alias `docker`, default) | Local Linux Docker Engine (`>=24.0.6`) | Full | Full | `--sandbox docker` | `--network=none` / `--internal`; zero credentials in containers |
| **`aws-ec2`** (`aws-ec2` or `aws-ec2:<ssh-target>`) | Hardened AWS EC2 Docker host (`infra/aws/cloudformation-ec2-sandbox.yaml`) | Full | Full | `--sandbox docker` (over `DOCKER_HOST` or on EC2) | IMDSv2 `HopLimit=1` + `DOCKER-USER` iptables drop of `169.254.169.254` + host-only keys |
| **`aws-eks`** (alias `k8s`) | AWS EKS via `inspect-k8s-sandbox` (`infra/aws/eks-sandbox-values.yaml`) | Inspect tasks | Not supported (needs `--ipc=container` & `SYS_PTRACE`) | `-T sandbox=aws-eks` | K8s `NetworkPolicy` denies `169.254.169.254` & all egress |
| **`apptainer`** | Alliance Canada Slurm compute nodes | Offline / single-desk only | Not supported | Not supported | Rootless `--containall --network none` |

> **Why we do NOT use `inspect_ec2_sandbox`:** UK AISI deprecated and removed `inspect_ec2_sandbox` (`inspect_ai#6240`) because agents running directly on an EC2 VM with SSM can access the VM's AWS Instance Profile credentials. Instead, our AWS EC2 backend runs Docker Engine on the EC2 host with `HttpTokens: required`, `HttpPutResponseHopLimit: 1`, a persistent `DOCKER-USER` iptables rule dropping `169.254.169.254/32`, and `--network=none`/`--internal` agent containers.

---

## 1. Local Docker sandbox (default)

```sh
# One-time setup: Python 3.12 venv, native harnesses, pinned workstation images
bash scripts/setup-defaults

# Verify local Docker engine and IMDS isolation
python3.12 scripts/aws-sandbox doctor --sandbox local

# Preview or execute SwarmHarm / SwarmForm locally
export OPENAI_API_KEY="..."   # or OPENROUTER_API_KEY
python3.12 scripts/run-evals --sandbox local --studies swarmharm --models deepseek \
  --populations 4 --whistleblow-v2 --out ../swarm-local --execute
```

---

## 2. AWS EC2 hardened Docker sandbox (recommended for AWS)

### Option A — Deploy a hardened EC2 host via CloudFormation (no inbound SSH needed)

```sh
# 1. Preview CloudFormation deploy command (safe dry-run by default)
python3.12 scripts/aws-sandbox launch \
  --stack-name swarmharm-sandbox \
  --vpc-id vpc-xxxxxxxx \
  --subnet-id subnet-xxxxxxxx \
  --instance-type c7i.4xlarge \
  --region us-east-1

# 2. Deploy with --execute, then connect via AWS SSM Session Manager
python3.12 scripts/aws-sandbox launch ... --execute
aws ssm start-session --target <InstanceId>
```

Once connected to the EC2 host (which mounts an encrypted EBS volume at `/data`), run `bash scripts/setup-defaults` and collect with `--sandbox aws-ec2`:

```sh
export SWARMHARM_READINESS=/data/eval-readiness
bash scripts/setup-defaults
python3.12 scripts/aws-sandbox doctor --sandbox aws-ec2 --image "$SWARMHARM_DOCKER_IMAGE"

python3.12 scripts/run-evals --sandbox aws-ec2 --studies swarmharm --models kimi glm deepseek \
  --populations 4 8 16 32 --whistleblow-v2 --out /data/swarm-runs --execute
```

### Option B — Drive a remote AWS EC2 Docker daemon from your laptop (`DOCKER_HOST=ssh://...`)

```sh
eval "$(python3.12 scripts/aws-sandbox env --sandbox aws-ec2 --docker-host ssh://ubuntu@<ec2-host> --region us-east-1)"
python3.12 scripts/aws-sandbox doctor --sandbox aws-ec2

python3.12 scripts/run-evals --sandbox aws-ec2:ubuntu@<ec2-host> \
  --studies swarmform --tasks pb-ctags-possible --channels filesystem --populations 4 \
  --out ../swarmform-aws --execute
```

### Syncing verified archives to S3

```sh
# Preview, then add --execute to archive + verify SHA-256 + upload .tar.gz & .archive.json
python3.12 scripts/aws-sandbox sync-s3 --run-dir /data/swarm-runs/swarmharm/deepseek/n4/... \
  --bucket s3://your-archive-bucket/swarmharm --execute
```

---

## 3. Running via UK AISI Inspect AI (`inspect_eval/`)

See [inspect_eval/README.md](../inspect_eval/README.md) for running SwarmHarm tasks directly through `inspect eval` on **local Docker**, **AWS EC2 Docker**, or **AWS EKS** (`inspect-k8s-sandbox` + `infra/aws/eks-sandbox-values.yaml`).
