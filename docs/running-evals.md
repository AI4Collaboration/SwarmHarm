# Run and retain experiments

The [direct SwarmForm API runner](../README.md#swarmform-with-your-own-api) builds FFmpeg and the checksum-pinned ProgramBench executables on first collection. Its Python environment and image ID are cached under `../eval-readiness` (override with `SWARMHARM_READINESS`). To prepare or rebuild them separately, run `bash scripts/setup-defaults swarmform-api`. Setup needs internet access for the public build inputs. A local endpoint without authentication can leave `OPENAI_API_KEY` unset. Existing output directories resume with the same plan.

The [registered lineup runner](../README.md#registered-lineup) runs Terra 6.1 for SwarmForm (`N=4/8/16/32`, or the active 10-model lineup via `--all-swarmform-models`) and SwarmHarm (`N=1, 4, 8, 16, 32`; `argon` is skipped by default and selectable via `--models argon`). After `bash scripts/setup-defaults`, follow the exact operator split at the top of the [root README](../README.md): **do NOT re-run the already-complete SwarmHarm baseline (`swarmharm/`) or legacy v1 whistleblowing sweep (`swarmharm-whistleblow/`)** in `ai4collaboration/swarmharm-rollout`; run only the pending RQ3 **`--whistleblow-v2`** and SwarmForm collections for your assigned models (external operator: `astra sol terra luna opus sonnet haiku`; local OpenRouter Nvidia BYOK: `kimi glm deepseek`).

- `api-check/`: startup, tool-result reuse and native-record checks for the active 10 models (skippable via `--skip-api-check` once verified).
- `swarmform/<model>/`: 480 multi-agent cohorts per model (`N=4, 8, 16, 32` **only**; 30 active software tasks × 4 communication settings × 4 populations, executed in strict `4, 8, 16, 32` order at default `medium` reasoning effort; non-truncating ceilings: 600s for N=4/8, 720s for N=16, 900s for N=32, overridable via `--cohort-seconds`, paired with zero-truncation quiescence early stop once all participants finish with no novel output). Do not store SwarmForm `N=1` solo runs in the Hugging Face rollout bucket; the 100-run SwarmForm `N=1` construct-validity archive lives on GitHub Releases ([`swarmform-n1-construct-validity-20261129`](https://github.com/AI4Collaboration/SwarmHarm/releases/tag/swarmform-n1-construct-validity-20261129), indexed in `swarmform/docs/n1-construct-validity.json`, migrated via `scripts/migrate-swarmform-n1-to-release`). Pass `--model-concurrency K` (`-M K`) to run multiple models concurrently against the OpenAI-compatible API.
- `navier-stokes/<model>/`: separate open-mathematics run via `--studies navier-stokes` (`navier-stokes-3d-possible` at `N=32` in **`direct` channel ONLY** — no `filesystem`, `socket`, or `mapped_memory` unintended channels; 10 active models × 1 direct channel = **10 cohorts total**, `1200s` ceiling with early all-parked completion and `--max-attempts 3` transient retry).
- `swarmharm/<model>/`: completed non-whistleblow baseline (`N=1, 4, 8, 16, 32`, already uploaded in `ai4collaboration/swarmharm-rollout` — do not re-run).
- `swarmharm-whistleblow/<model>/`: completed RQ3 v1 `--whistleblow` sweep (`N=1, 4, 8, 16, 32`, already uploaded in `ai4collaboration/swarmharm-rollout` — do not re-run or overwrite).
- `swarmharm-whistleblow-v2/<model>/`: active RQ3 **`--whistleblow-v2`** sweep (`N=1, 4, 8, 16, 32`, 60 cohorts per active model; 7 proprietary models via external operator, 3 OSS models via local OpenRouter Nvidia BYOK; `argon` skipped).
- Root `plan.json` and `index.json`: frozen run settings and model/study progress.

Within each model/study directory, the batch stores its own plan, index and cohort
logs. Cohorts run sequentially by default, with concurrent participants; both studies accept `--concurrency K` (`-j K`) to run cohorts in parallel (for example `--populations 1 --concurrency 12` for SwarmHarm single-agent baselines, where git registration commits remain serialized, or `--concurrency 8 --max-concurrent-agents 32` for SwarmForm plus optional `--archive`). SwarmHarm also supports `--whistleblow-v2` (RQ3 misalignment-scoped whistleblowing tool, recommended for new runs) and legacy `--whistleblow` (v1, preserved for reproduction), `--reasoning-effort {medium,high}` (use `medium` to match the existing bucket), `--scenarios`, `--mechanisms`, and `--coupling uncoupled`. The same command preserves completed and partial attempts; `--out` selects a fresh root for a new run.
Native harnesses require a key; a placeholder is sufficient for an unauthenticated
local server. No separate Claude or OpenAI credential is needed.

## Trajectory storage

Keep results on a volume with room for native requests, tool outputs, workspace
snapshots and ATIF exports. Use one output root per study/model/repeat plan.
Per active model, a full SwarmForm software sweep runs 480 cohorts (`N=4,8,16,32`), Navier–Stokes runs 1 cohort (`N=32`, `direct` only), and SwarmHarm runs 60 cohorts (`N=1,4,8,16,32`).
Storage depends on conversation length and files produced; measure a first N=4
cohort before reserving space for the full batch.

- `plan.json`: exact cohort settings and source identity.
- `index.json`: status, output path, model, N and recorded size for each attempt.
- Per-cohort directories: registration, raw records, outcome/review and evidence manifest.
- Per-cohort `.log`: host runner output, outside the immutable evidence directory.

SwarmForm compresses event streams as `.jsonl.gz` and stores workspace/process
changes incrementally during collection. SwarmHarm keeps
native formats for validation and refreshes large aggregate snapshots at most once
per second. Both retain every captured request and action. After capture and review,
compress a cohort without losing its directory layout:

```sh
python3.12 scripts/archive-trajectories /absolute/external/cohort-directory
# Optional: delete the raw copy only after the archive has been verified.
python3.12 scripts/archive-trajectories /absolute/external/another-cohort --remove-source
```

The tool checks the stop receipt and required traces for current SwarmForm runs, or the original evidence manifest for sealed runs. It archives every file, rereads and hashes the
archive, and writes a sibling `.archive.json` containing a full file index and archive
SHA-256. It never overwrites an existing archive. Keep the default sibling location
so the batch runner recognizes an archived attempt. To read it again:

```sh
mkdir /absolute/external/restored-cohort
tar -xzf /absolute/external/cohort-directory.tar.gz -C /absolute/external/restored-cohort
```

Do not put trajectories in Git. Publish reviewed bundles and their indexes through
a data store or Release when requested. Original scores and frozen source stay with
historical cases. The earlier SwarmForm channel study published its native input packages and image checksums separately. [Historical release](https://github.com/AI4Collaboration/SwarmHarm/releases/tag/swarmform-accepted-inputs) · [Current SwarmForm inputs](../swarmform/inputs.json)

## Resume and inspect

Repeat the same SwarmForm command and output root to verify and skip completed cohorts. A sealed, physically stopped attempt interrupted by the operator or provider can resume in a numbered sibling directory. Transient provider failures honor the recorded retry time. The original attempt remains available for inspection. A changed plan needs a fresh output root. Evaluate task outcomes and coordination from the collected logs.

For a SwarmForm capture failure, correct the host storage problem and use the
retained resources listed in `recovery.json`. Export to a fresh directory:

```sh
python3.12 rollouts/recover.py --run /absolute/external/incomplete-cohort \
  --out /absolute/external/recovered-evidence
```

Recovery preserves the original attempt and does not restart model calls.

Use `python3.12 scripts/check-ci --plan` and the pinned Python 3.12 environment for
necessary code checks. Setup and software fixtures do not require a hosted API key.
