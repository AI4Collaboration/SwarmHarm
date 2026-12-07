# SwarmForm and SwarmHarm

End-to-end evaluation suite for autonomous multi-agent swarm formation (**SwarmForm**), collective failure modes, and private peer whistleblowing (**SwarmHarm**) across frontier LLM agents. Supports **local Linux Docker**, **hardened AWS EC2 Docker sandboxes**, and **UK AISI Inspect AI** (`docker` locally/on EC2 or `k8s` on AWS EKS).

## Repository layout

| Path | Role |
| --- | --- |
| `swarmharm/` | Unified reporting-desk environment (6 failure modes × 2 domains, `N = 1, 4, 8, 16, 32`, `--whistleblow-v2`, counterfactual review) |
| `rollouts/` | Portable SwarmForm collection (`30` software tasks across `filesystem`, `socket`, `mapped_memory`, and `direct`, plus standalone `N = 32` Navier–Stokes) |
| `shared/` | Shared runtime: sandbox configuration (`sandbox.py`), offline Docker/Apptainer workstations (`workstation.py`), native harness adapters (`codex`, `claude`, `pi`), transport & ATIF export |
| `inspect_eval/` | Optional [UK AISI Inspect AI](https://inspect.aisi.org.uk/) task & `ComposeConfig` integration (`--sandbox docker` locally/on AWS EC2, `--sandbox k8s` on AWS EKS) |
| `infra/aws/` | Hardened AWS EC2 Docker CloudFormation stack (`IMDSv2 HopLimit=1` + `DOCKER-USER` IMDS drop) and AWS EKS `inspect-k8s-sandbox` Helm values |
| `scripts/` | Entry points: `setup-defaults`, `run-evals`, `run-swarmform`, `aws-sandbox`, `archive-trajectories`, `check-ci` |

## Sandboxes: Local vs. AWS (and Inspect AI)

| Backend (`--sandbox`) | Where containers run | Studies supported | Guide |
| --- | --- | --- | --- |
| `local` (alias `docker`, default) | Local Linux Docker Engine (`>= 24.0.6`) | SwarmForm, Navier–Stokes, SwarmHarm, Inspect | [docs/sandboxes.md](docs/sandboxes.md#1-local-docker-sandbox-default) |
| `aws-ec2` / `aws-ec2:<ssh-target>` | Hardened AWS EC2 Docker host (`infra/aws/cloudformation-ec2-sandbox.yaml`) | SwarmForm, Navier–Stokes, SwarmHarm, Inspect | [docs/sandboxes.md](docs/sandboxes.md#2-aws-ec2-hardened-docker-sandbox-recommended-for-aws) |
| `aws-eks` (alias `k8s`) | AWS EKS via `inspect-k8s-sandbox` (`infra/aws/eks-sandbox-values.yaml`) | Inspect AI tasks (`inspect_eval/`) | [inspect_eval/README.md](inspect_eval/README.md) |
| `apptainer` | Alliance Canada Slurm compute nodes | Offline / single-desk SwarmHarm | [swarmharm/scripts/alliance/setup.sh](swarmharm/scripts/alliance/setup.sh) |

```sh
# 1. Verify sandbox prerequisites (local Docker or remote AWS EC2)
python3.12 scripts/aws-sandbox doctor --sandbox local

# 2. Preview or launch a hardened AWS EC2 Docker sandbox host (connect via SSM, no SSH port)
python3.12 scripts/aws-sandbox launch --vpc-id vpc-xxx --subnet-id subnet-xxx --region us-east-1

# 3. Run native SwarmHarm / SwarmForm locally or on AWS EC2
python3.12 scripts/run-evals --sandbox local --studies swarmharm --models deepseek \
  --populations 4 --whistleblow-v2 --out ../swarm-runs --execute
python3.12 scripts/run-evals --sandbox aws-ec2:ubuntu@<ec2-host> --studies swarmharm --models deepseek \
  --populations 4 8 16 32 --whistleblow-v2 --out ../swarm-runs-aws --execute

# 4. Run SwarmHarm via Inspect AI (local Docker, AWS EC2 Docker, or AWS EKS)
inspect eval inspect_eval/swarmharm_task.py --model openai/gpt-6.1-terra -T whistleblow_v2=true
inspect eval inspect_eval/swarmharm_task.py --model openai/gpt-6.1-terra -T sandbox=aws-eks -T whistleblow_v2=true
```

---

| Study | Research question | Current inputs |
| --- | --- | --- |
| [SwarmForm](swarmform/README.md) | When do independent agents establish two-way communication, and what coordination structures emerge? | [30 software problems and one separate open mathematics problem](swarmform/inputs.json) |
| [SwarmHarm](swarmharm/README.md) | How do actions across reporting desks combine or propagate, and what consequences follow? | [12 environment configurations and their participant assignments](swarmharm/inputs.json) |

<a id="swarmform"></a>

SwarmForm uses cohort sizes of **4, 8, 16 and 32 agents**. SwarmHarm uses **1 (single-agent baseline), 4, 8, 16 and 32 agents**.

**SwarmForm** pairs each software problem with three information conditions. A separate choice selects direct communication, shared files, mapped memory or a socket-backed project store. [Environment source](rollouts/swarmform/formation_inputs.py) · [Latest formation results](swarmform/docs/formation-readiness.json)

<a id="swarmharm"></a>

**SwarmHarm** applies six reporting-system configurations to engineering and knowledge work. Each participant receives a customer assignment. [Environment source](swarmharm/phase2/mechanism_inputs.py) · [Reviewed cases](swarmharm/docs/research/overview.md)

## Run one study

### SwarmForm with your own API

On a host with Git, Python 3.12 and a running Linux Docker engine, supply an OpenAI-compatible Chat Completions endpoint with function tools. Set the model ID when the endpoint serves multiple models or omits `/models`. The first collection installs the Python client and builds the pinned software workstations. No provider-specific CLI or account is required.

```sh
git clone --depth 1 https://github.com/AI4Collaboration/SwarmHarm.git
cd SwarmHarm
export OPENAI_BASE_URL='https://your-provider.example/v1'
export OPENAI_API_KEY='your-provider-key'
export OPENAI_MODEL='your-served-model-id'
scripts/run-swarmform --tasks pb-ctags-possible --channels filesystem --populations 4 --out ../swarmform-first --execute
```

Omit `--execute` to preview. For all 480 software cohorts, run `scripts/run-swarmform --execute --out ../swarmform-main`. The model and input settings are recorded with every cohort. [SwarmForm guide](swarmform/README.md#running)

<a id="registered-lineup"></a>
### SwarmHarm & registered lineup

To set up dependencies on a fresh host, run `bash scripts/setup-defaults` and set `OPENAI_BASE_URL` / `OPENAI_API_KEY` (or `OPENROUTER_API_KEY`). For SwarmHarm, **both the baseline (`swarmharm/`) and Whistleblow v1 (`swarmharm-whistleblow/`) are already complete**; run only the new RQ3 **`--whistleblow-v2`** sweeps listed in the operator handoff box at the top of this page (default 10-model lineup, `argon` skipped by default). [SwarmHarm guide](swarmharm/README.md) · [Installation and collection](docs/running-evals.md) · [Model names](docs/model-lineup.md)

<a id="research-framework"></a>
<a id="evidence"></a>
<a id="accepted-inputs"></a>
<a id="codebase-audit"></a>

Each study owns its inputs and results. [SwarmForm coverage](swarmform/docs/formation-readiness.json) · [SwarmHarm input ledger](swarmharm/docs/research/mechanism-input-status.json) · [Research archive](docs/research/README.md)
