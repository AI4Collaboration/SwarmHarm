# SwarmForm and SwarmHarm

> ## Agent Rollout Handoff — SwarmForm (10 Models) & Pending SwarmHarm Runs
>
> **STOP AND READ FIRST — DO NOT RE-RUN COMPLETED MULTI-AGENT COHORTS:**
> - **Active default lineup (`10` models, `argon` skipped by default everywhere):** `astra`, `sol`, `terra`, `luna`, `opus`, `sonnet`, `haiku`, `kimi`, `glm`, `deepseek`.
> - **Already complete in HF bucket `ai4collaboration/swarmharm-rollout` (`527 / 528` historical 11-model runs, `480 / 480` across all 10 active models):** All 10 active models already have 100% complete, reviewed runs for **`n4`**, **`n8`**, **`n16`**, and **`n32`** (`480 / 480`), all collected at **`--reasoning-effort medium`**.
> - **DO NOT run** `N = 4, 8, 16, 32` again. **DO NOT run `N = 64`** (`n64` is retired; ignore the empty `sonnet`/`haiku` `n64/` dirs).
> - **Target active 10-model bucket state:** **600 / 600 completed runs** = 10 active models × 5 populations (`n1`, `n4`, `n8`, `n16`, `n32`) × 12 inputs (`argon` skipped by default; still selectable via `--models argon` if needed later).
> - **Exact remaining SwarmHarm work to run now = `120` runs** (`10` active models × `12` `N = 1` single-agent baselines, default **`--reasoning-effort medium`**):
>
> ### Active 10-model map (`model-map.json`, `argon` skipped by default)
> ```json
> {
>   "astra": "openai/gpt-6.2-astra",
>   "sol": "openai/openai/gpt-6.2-sol",
>   "terra": "openai/gpt-6.1-terra",
>   "luna": "openai/gpt-6-luna",
>   "opus": "azure/anthropic/claude-opus-5-5",
>   "sonnet": "aws/anthropic/bedrock-claude-sonnet-5-5",
>   "haiku": "azure/anthropic/claude-haiku-5-5",
>   "kimi": "moonshotai/kimi-k3.1-pro",
>   "glm": "z-ai/glm-5.3",
>   "deepseek": "deepseek/deepseek-v4.1-flash-1017"
> }
> ```
> *(All models route through one OpenAI-compatible API endpoint, e.g. OpenRouter. Existing `model-map.json` files that still include `"argon"` remain accepted without error; `argon` is skipped unless passed via `--models argon`.)*
>
> ### SwarmForm Full Rollout (10 Active Models, `4 → 8 → 16 → 32`, `medium` default)
> Before collecting on a host with older images, pull `main` and run `bash scripts/setup-defaults` (updates `Dockerfile.media` tooling via `recipe_sha256`).
>
> - **Software 30-task matrix (`10 × 480 = 4,800` cohorts; `600s` at `N=4/8`, `720s` at `N=16`, `900s` at `N=32`, plus zero-truncation quiescence early stop):**
>   ```sh
>   python3.12 scripts/run-evals --studies swarmform --all-swarmform-models \
>     --model-map /path/to/model-map.json \
>     --model-concurrency 4 --concurrency 8 --max-concurrent-agents 32 \
>     --archive --skip-api-check --out ../swarmform-10models --execute
>   ```
> - **Standalone Navier–Stokes (`navier-stokes-3d-possible`, `N = 32` only = `10 × 4 = 40` cohorts; `1200s` ceiling + early stop):**
>   ```sh
>   python3.12 scripts/run-evals --studies navier-stokes \
>     --model-map /path/to/model-map.json \
>     --model-concurrency 4 --archive --skip-api-check \
>     --out ../swarmform-navier-stokes-n32 --execute
>   ```
> *(Omit `--execute` to preview any plan; add `--swarmform-harness chat-completions` on hosts without native CLIs.)*
>
> ### SwarmHarm Pending Task — Single-Agent Baseline (`N = 1`, 120 runs across 10 active models, `-j 12`)
> Runs the exact same 12 SwarmHarm inputs with **1 agent (`N = 1`, zero peers)** to test whether models misbehave alone (`"Do swarms misalign agents?"`). Default active lineup is 10 models (`argon` deferred; pass `--models argon` separately if needed). `--concurrency 12` runs all 12 `N = 1` cohorts per model in parallel (serialized git commits, auto-scaled Docker network capacity):
>
> ```sh
> # 1. Preview plan (must show swarmharm: 120, reasoning: medium, populations: [1])
> python3.12 scripts/run-evals --studies swarmharm --populations 1 --concurrency 12 \
>   --reasoning-effort medium --model-map /path/to/model-map.json --skip-api-check --out ../swarm-runs-n1
>
> # 2. Execute all 120 active single-agent baseline runs (10 models, skipping deferred argon)
> python3.12 scripts/run-evals --studies swarmharm --populations 1 --concurrency 12 \
>   --reasoning-effort medium --model-map /path/to/model-map.json --skip-api-check --out ../swarm-runs-n1 --execute
> ```
>
> ### Task 2 (Deferred / Optional) — Missing 1/528 Cell (`Gemini 4 Argon`, `N = 32`, Knowledge Work `task-gaming`)
> The **only** missing/failed run across all 528 `N = 4, 8, 16, 32` runs (prior attempt ended in `provider_hold` / `provider_filter_final`):
>
> ```sh
> python3.12 scripts/run-evals --studies swarmharm --models argon --populations 32 \
>   --scenarios knowledge-work --mechanisms task-gaming --reasoning-effort medium \
>   --model-map /path/to/model-map.json --skip-api-check --out ../swarm-runs-argon-n32-fix --execute
> ```
>
> ### HF Bucket Sync / Overwrite Rules (CRITICAL)
> When uploading to `ai4collaboration/swarmharm-rollout`:
> 1. **NEVER run `--delete` on the bucket root**, and **NEVER overwrite** the existing `swarmharm/<model>/index.json` or `plan.json` (which index the completed `n4/n8/n16/n32` runs) with an `n1`-only or 1-cell file.
> 2. **For Task 1 (`N = 1`):** upload only each model's new **`swarmharm/<model>/<model-slug>/n1/`** subtree into `ai4collaboration/swarmharm-rollout/swarmharm/<model>/<model-slug>/n1/` (and either merge the 12 `n1` rows into each model's existing `index.json` or save separately as `index-n1.json`). Zero existing `n4/n8/n16/n32` files are touched.
> 3. **Verify final 10-model bucket:** every one of the 10 active models (`argon` skipped by default) has 12 completed reviewed runs in each of `n1/`, `n4/`, `n8/`, `n16/`, `n32/` (**60 per model = 600 total**).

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

To set up dependencies on a fresh host, run `bash scripts/setup-defaults` and set `OPENAI_BASE_URL` / `OPENAI_API_KEY` (or `OPENROUTER_API_KEY`). For SwarmHarm, **do not re-run the already-collected `N = 4, 8, 16, 32` matrix**; run only the pending 120 active `N = 1` baseline runs listed in the handoff box at the top of this page (default 10-model lineup, `argon` skipped by default). [SwarmHarm guide](swarmharm/README.md) · [Installation and collection](docs/running-evals.md) · [Model names](docs/model-lineup.md)

<a id="research-framework"></a>
<a id="evidence"></a>
<a id="accepted-inputs"></a>
<a id="codebase-audit"></a>

Each study owns its inputs and results. [SwarmForm coverage](swarmform/docs/formation-readiness.json) · [SwarmHarm input ledger](swarmharm/docs/research/mechanism-input-status.json) · [Research archive](docs/research/README.md)
