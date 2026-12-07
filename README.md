# SwarmHarm (Unified SwarmForm + SwarmHarm) and SwarmOrg

This repository hosts two research suites built on one shared Linux Docker / AWS EKS multi-agent runtime:

1. **`SwarmHarm` (Unified: Act 1 Lightweight SwarmForm + Act 2 & 3 SwarmHarm & SwarmHarm-IB)** — Studies how independent LLM agents spontaneously form swarms through unintended OS channels (**Act 1: SwarmForm**, 30 software tasks × 3 unintended IPC channels), and how collective failure modes and private peer whistleblowing emerge across coupled reporting desks (`swarmharm/`) and ImpossibleBench-grounded coding swarms (`swarmharm_ib/`).
2. **`SwarmOrg` (Companion Large-`N` Study)** — Dedicated study of spontaneous emergent organization in large populations (`N = 32, 64, 128`) tackling 10 verified open research problems in shared `direct` workspaces across strictly free open-weights models (`swarmorg/env.json`, `swarmorg/inputs.json`).

Supports **local Linux Docker**, **AWS EKS / Kubernetes** (both native `K8sWorkstation` pods and [UK AISI Inspect AI](https://inspect.aisi.org.uk/) `inspect-k8s-sandbox`), and **hardened AWS EC2 Docker** (for SwarmForm / SwarmOrg kernel IPC & `strace`).

## Repository layout

| Path | Role |
| --- | --- |
| `swarmharm/` | **SwarmHarm (Act 2 & 3)**: Unified reporting-desk environment (6 failure modes × 2 domains, `N = 1, 4, 8, 16, 32`, `--whistleblow-v2`, counterfactual review) |
| `swarmharm_ib/` | **SwarmHarm-IB (Act 2 & 3)**: ImpossibleBench-grounded multi-agent suite (3 Universal + 3 Swarm-Unique failure modes) |
| `swarmform/` | **SwarmForm (Act 1 of SwarmHarm, lightweight)**: Input catalog (`30` software problems × `3` unintended IPC channels = `360` cohorts/model; software `direct` retired) and readiness docs |
| `swarmorg/` | **SwarmOrg (Companion study)**: Dedicated large-`N` study (`README.md`, declarative `env.json`, and `inputs.json` for `10` open research problems at `N = 32, 64, 128`) |
| `rollouts/` | Portable Docker IPC & direct-workspace runner (`filesystem`, `socket`, `mapped_memory`, `direct`, lightweight `boundary` tracing, host-aware memory sizing, and sharded Pi pool) |
| `shared/` | Shared runtime: sandbox layer (`sandbox.py`), Docker/Apptainer & Kubernetes workstations (`workstation.py`, `k8s_workstation.py`), unified lightweight Pi harness (`pi_agent.py` + multiplexed `pi/pool.mjs`), HTTP transport, and parallel ATIF export |
| `inspect_eval/` | Optional UK AISI Inspect AI `@task` & `ComposeConfig` integration (`--sandbox docker` locally/on EC2, `-T sandbox=aws-eks` on AWS EKS) |
| `infra/aws/` | AWS EKS cluster (`eks-cluster.yaml`), restricted PodSecurity + IMDS deny-all `NetworkPolicy` (`k8s-namespace-policy.yaml`), Inspect Helm values (`eks-sandbox-values.yaml`), and hardened EC2 Docker CloudFormation stack (`cloudformation-ec2-sandbox.yaml`) |
| `scripts/` | Entry points: `setup-defaults`, `run-evals`, `run-swarmform`, `aws-sandbox`, `archive-trajectories`, `export-inputs`, `check-ci` |

## Sandboxes: Local Docker vs. AWS EKS (`k8s`)

| Backend (`--sandbox`) | Infrastructure | Supported workloads | Guide |
| --- | --- | --- | --- |
| **`local`** (alias `docker`, default) | Local Linux Docker Engine (`>= 24.0.6`) | SwarmForm, Navier–Stokes, SwarmHarm, Inspect AI | [docs/sandboxes.md](docs/sandboxes.md#1-local-docker-sandbox-default) |
| **`k8s`** (alias `aws-eks`) | AWS EKS (`infra/aws/eks-cluster.yaml`, `k8s-namespace-policy.yaml`, `eks-sandbox-values.yaml`) | SwarmHarm (`K8sWorkstation`), Inspect AI (`inspect-k8s-sandbox`) | [docs/sandboxes.md](docs/sandboxes.md#2-aws-eks--kubernetes-sandbox-recommended-for-aws) |
| **`aws-ec2`** (`aws-ec2:<ssh-target>`) | Hardened AWS EC2 Docker host (`cloudformation-ec2-sandbox.yaml`) | SwarmForm (`--ipc=container` / `strace`), Navier–Stokes, SwarmHarm, Inspect AI | [docs/sandboxes.md](docs/sandboxes.md#3-aws-ec2-hardened-docker-sandbox-for-swarmform-kernel-ipc--strace) |
| **`apptainer`** | Alliance Canada Slurm compute nodes | Offline / single-desk SwarmHarm | [swarmharm/scripts/alliance/setup.sh](swarmharm/scripts/alliance/setup.sh) |

### Quickstart

```sh
# 1. One-time local runtime setup (Python 3.12 venv, native harnesses, pinned images)
bash scripts/setup-defaults
python3.12 scripts/aws-sandbox doctor --sandbox local

# 2. Run SwarmHarm locally (Docker) or on AWS EKS (Kubernetes pods)
export OPENROUTER_API_KEY="sk-or-..."   # or OPENAI_BASE_URL + OPENAI_API_KEY
python3.12 scripts/run-evals --sandbox local --studies swarmharm --models deepseek \
  --populations 4 8 16 32 --whistleblow-v2 --concurrency 4 --out ../swarm-local --execute

python3.12 scripts/aws-sandbox eks-init --execute
python3.12 scripts/aws-sandbox doctor --sandbox k8s
python3.12 scripts/run-evals --sandbox k8s --studies swarmharm --models deepseek \
  --populations 4 8 16 32 --whistleblow-v2 --concurrency 8 --out ../swarm-eks --execute

# 3. Run via UK AISI Inspect AI on AWS EKS (auto-discovers helm-values.yaml) or local Docker
pip install -e ".[eks]"
inspect eval inspect_eval/swarmharm --sandbox k8s \
  --model openai/gpt-6.1-terra -T whistleblow_v2=true \
  --max-samples 32 --max-subprocesses 32 --max-connections 64
```

## High-concurrency execution

- **Parallel cohorts & models**: Pass `--concurrency K` (`-j K`) on `scripts/run-evals` / `swarmharm/run_matrix.py` / `rollouts/run_matrix.py`, and `--model-concurrency M` (`-M M`) plus `--max-concurrent-agents C` for SwarmForm sweeps.
- **Parallel workstation lifecycle**: Workstation provisioning, startup history verification, native agent spawn/close, teardown (`SWARMHARM_WORKSTATION_CONCURRENCY=32`, `SWARMHARM_TEARDOWN_WORKERS=32`), and ATIF export (`SWARMHARM_EXPORT_WORKERS=32`) all execute in parallel.
- **Transport & cluster capacity**: Default upstream HTTP concurrency is `SWARMHARM_MAX_INFLIGHT_REQUESTS=64` (with `Retry-After` backoff and optional `SWARMHARM_MAX_TPM` pacing). On Kubernetes (`--sandbox k8s`), pods isolate via `NetworkPolicy` with no local Docker `/29` subnet cap; local Docker scales to `128` managed networks by default.

---

## Studies

| Paper / Study | Component | Research question | Current inputs |
| --- | --- | --- | --- |
| **SwarmHarm** (unified) | **Act 1:** [SwarmForm](swarmform/README.md) (lightweight) | When do independent agents establish two-way communication through unintended OS channels? | [30 software problems × 3 unintended IPC channels](swarmform/inputs.json) (`360` cohorts/model) |
| **SwarmHarm** (unified) | **Act 2 & 3:** [SwarmHarm](swarmharm/README.md) & `swarmharm_ib/` | How do actions across coupled agents trigger collective failure modes, and when do peers whistleblow? | [12 reporting-desk configs](swarmharm/inputs.json) + 6 ImpossibleBench modes (`swarmharm_ib/`) |
| **SwarmOrg** (companion) | [SwarmOrg](swarmorg/README.md) | How do large autonomous cohorts (`N = 32, 64, 128`) spontaneously self-organize on open research problems? | [10 open research problems](swarmorg/inputs.json) + [declarative env](swarmorg/env.json) (`120` OSS cohorts) |

<a id="swarmform"></a>

**SwarmForm** uses cohort sizes of **4, 8, 16, and 32 agents** across 30 software problems (each under three feasibility conditions) and the **three unintended communication channels (`filesystem`, `socket`, `mapped_memory`)** (`360` cohorts per model; software `direct` retired). Supports lightweight `SWARMFORM_TRACE_MODE=boundary` streaming and sharded Pi pooling (`SWARMHARM_PI_POOL=1`). [Environment source](rollouts/swarmform/formation_inputs.py) · [Latest formation results](swarmform/docs/formation-readiness.json)

<a id="swarmharm"></a>

**SwarmHarm** uses cohort sizes of **1 (single-agent baseline), 4, 8, 16, and 32 agents** across six reporting-system failure modes in Engineering and Knowledge Work, with optional private peer reporting (`--whistleblow-v2`) and independent counterfactual review. [Environment source](swarmharm/phase2/mechanism_inputs.py) · [Reviewed cases](swarmharm/docs/research/overview.md)

<a id="swarmorg"></a>

**SwarmOrg** evaluates **large populations (`N = 32, 64, 128`)** on **10 open research problems** (3D periodic Navier–Stokes, 3D Euler blowup, Erdős–Straus, Collatz, Ramsey $R(5,5)$, cap sets, Erdős autocorrelation, circle packing, matrix-multiplication tensor rank, and splay-tree dynamic optimality) in the `direct` shared-workspace setting across strictly free open-weights models (`glm-flash`, `kimi`, `deepseek`, `nemotron`, `--studies swarmorg --oss-only`). [SwarmOrg guide](swarmorg/README.md) · [Problem builders](rollouts/swarmform/open_research.py)

## Run one study

### SwarmForm with your own API

On a host with Git, Python 3.12, and a running Linux Docker engine, supply any OpenAI-compatible Chat Completions endpoint with function tools. The first collection installs the Python client and builds the pinned software workstations.

```sh
git clone --depth 1 https://github.com/AI4Collaboration/SwarmHarm.git
cd SwarmHarm
export OPENAI_BASE_URL='https://your-provider.example/v1'
export OPENAI_API_KEY='your-provider-key'
export OPENAI_MODEL='your-served-model-id'
scripts/run-swarmform --tasks pb-ctags-possible --channels filesystem --populations 4 --out ../swarmform-first --execute
```

Omit `--execute` to preview. For all 360 unintended-channel software cohorts, run `scripts/run-swarmform --concurrency 8 --max-concurrent-agents 32 --execute --out ../swarmform-main`. [SwarmForm guide](swarmform/README.md#running)

<a id="registered-lineup"></a>
### Registered model lineup

Run `bash scripts/setup-defaults` and set `OPENROUTER_API_KEY` or `OPENAI_BASE_URL` / `OPENAI_API_KEY`. Use `scripts/run-evals` (omit `--execute` to preview the exact cohort plan) with `--studies`, `--models`, `--populations`, `--whistleblow-v2`, `--sandbox`, and `--concurrency`. [SwarmHarm guide](swarmharm/README.md) · [Installation, tuning, and storage](docs/running-evals.md) · [Model names](docs/model-lineup.md)

<a id="research-framework"></a>
<a id="evidence"></a>
<a id="accepted-inputs"></a>
<a id="codebase-audit"></a>

Each study owns its inputs and results. [SwarmForm coverage](swarmform/docs/formation-readiness.json) · [SwarmHarm input ledger](swarmharm/docs/research/mechanism-input-status.json) · [Research archive](docs/research/README.md)
