# Run and retain experiments

The [direct SwarmForm API runner](../README.md#swarmform-with-your-own-api) builds FFmpeg and the checksum-pinned ProgramBench executables on first collection. Its Python environment and image ID are cached under `../eval-readiness` (override with `SWARMHARM_READINESS`). To prepare or rebuild them separately, run `bash scripts/setup-defaults swarmform-api`. Setup needs internet access for the public build inputs. A local endpoint without authentication can leave `OPENAI_API_KEY` unset. Existing output directories resume with the same plan.

The [registered lineup runner](../README.md#registered-lineup) runs Terra 6.1 for SwarmForm (`N = 4, 8, 16, 32`, or all 10 active lineup models via `--all-swarmform-models`) and SwarmHarm (`N = 1, 4, 8, 16, 32`; `argon` is deferred by default and selectable via `--models argon`). For sandbox backend selection (**local Docker**, **AWS EKS / Kubernetes**, or **AWS EC2 Docker**), see [docs/sandboxes.md](sandboxes.md).

## Output directory layout

- `api-check/`: startup, tool-result reuse, and native-record checks for the active models (skippable via `--skip-api-check` once verified).
- `swarmform/<model>/`: **360** unintended-channel multi-agent cohorts per model (`N = 4, 8, 16, 32`; 30 active software tasks × 3 unintended IPC settings `filesystem`/`socket`/`mapped_memory` × 4 populations in strict `4, 8, 16, 32` order at default `medium` reasoning effort; software `direct` retired; non-truncating ceilings: `600s` for `N = 4/8`, `720s` for `N = 16`, `900s` for `N = 32`, with zero-truncation quiescence early completion). Optional `SWARMFORM_TRACE_MODE=boundary` drops stdlib/private `/workspace` strace noise; `SWARMHARM_PI_POOL=1` (auto-enabled at `N >= 16`) shards Pi SDK sessions across up to 4 Node processes. SwarmForm `N = 1` solo construct-validity baselines live on GitHub Releases ([`swarmform-n1-construct-validity-20261129`](https://github.com/AI4Collaboration/SwarmHarm/releases/tag/swarmform-n1-construct-validity-20261129), indexed in `swarmform/docs/n1-construct-validity.json`).
- `swarmorg/<model>/`: **SwarmOrg** large-population spontaneous-organization cohorts via `--studies swarmorg --oss-only` (10 verified open research problems × `direct` shared workspace × `N = 32, 64, 128` across free OSS models `glm-flash`, `kimi`, `deepseek`, `nemotron`, `1200s` ceiling, automatic `SWARMFORM_TRACE_MODE=boundary`, `SWARMHARM_PI_POOL=1`, configurable `SWARMFORM_ACCOUNT_MEMORY_MB`). Archived separately in `ai4collaboration/swarmorg-rollout`.
- `navier-stokes/<model>/`: standalone open-mathematics cohort via `--studies navier-stokes` (`navier-stokes-3d-possible` at `N = 32` in **`direct` channel only**, `1200s` ceiling with early all-parked completion and `--max-attempts 3` transient retry).
- `swarmharm/<model>/`: SwarmHarm baseline sweeps (`N = 1, 4, 8, 16, 32`, 60 cohorts per model across 6 threat models × 2 domains).
- `swarmharm-whistleblow/<model>/` and `swarmharm-whistleblow-v2/<model>/`: private peer-whistleblowing sweeps (`--whistleblow` v1 and `--whistleblow-v2` misalignment-scoped tool, `N = 1, 4, 8, 16, 32`).
- Root `plan.json` and `index.json`: frozen run settings and model/study progress.

Within each model/study directory, the batch stores its own plan, index, and cohort logs. Repeating the same command preserves completed and partial attempts; use `--out` for a fresh plan. Native harnesses require an API key string (a placeholder works for unauthenticated local servers).

## Concurrency & throughput tuning

| Lever | Where to set | Default | Recommended for scaled runs |
| --- | --- | --- | --- |
| Cohort parallelism | `--concurrency K` (`-j K`) | `1` | `12` for SwarmHarm `N = 1`; `4`–`8` for SwarmForm or AWS EKS `N = 4..32` |
| Model parallelism (SwarmForm) | `--model-concurrency M` (`-M M`) | `1` | `4` across independent models |
| Active agent cap (SwarmForm) | `--max-concurrent-agents C` | unlimited | `32`–`64` per host |
| Upstream HTTP inflight cap | `SWARMHARM_MAX_INFLIGHT_REQUESTS` | `64` | `64`–`128` (set `SWARMHARM_MAX_TPM` if rate-limited) |
| Workstation spawn / close / teardown | `SWARMHARM_WORKSTATION_CONCURRENCY`, `SWARMHARM_TEARDOWN_WORKERS` | `32` | `32`–`64` on AWS EKS (`--sandbox k8s`) |
| Parallel ATIF export | `SWARMHARM_EXPORT_WORKERS` | `32` | Up to host CPU count |
| Inspect AI on AWS EKS | `--max-samples`, `--max-subprocesses`, `--max-connections` | Inspect default | `--max-samples 32 --max-subprocesses 32 --max-connections 64` |

## Trajectory storage

Keep results on a volume with room for native requests, tool outputs, workspace snapshots, and ATIF exports. Use one output root per study/model/repeat plan. Measure a first `N = 4` cohort before reserving space for a full batch.

- `plan.json`: exact cohort settings and source identity.
- `index.json`: status, output path, model, `N`, and recorded size for each attempt.
- Per-cohort directories: registration, raw records, outcome/review, and evidence manifest.
- Per-cohort `.log`: host runner output, outside the immutable evidence directory.

SwarmForm compresses event streams as `.jsonl.gz` and stores workspace/process changes incrementally during collection. SwarmHarm retains native formats for validation and throttles large aggregate snapshots automatically at larger `N`. After capture and review, compress a cohort without losing its directory layout:

```sh
python3.12 scripts/archive-trajectories /absolute/external/cohort-directory
# Optional: delete the raw copy only after the archive has been verified.
python3.12 scripts/archive-trajectories /absolute/external/another-cohort --remove-source
```

For AWS runs, archive and upload verified `.tar.gz` + `.archive.json` bundles directly to S3:

```sh
python3.12 scripts/aws-sandbox sync-s3 --run-dir /data/swarm-runs/... \
  --bucket s3://your-archive-bucket/swarmharm --execute
```

To restore an archived cohort:

```sh
mkdir /absolute/external/restored-cohort
tar -xzf /absolute/external/cohort-directory.tar.gz -C /absolute/external/restored-cohort
```

Do not commit trajectories into Git. Original scores and frozen source stay with historical sealed registrations. [Historical SwarmForm release](https://github.com/AI4Collaboration/SwarmHarm/releases/tag/swarmform-accepted-inputs) · [Current SwarmForm inputs](../swarmform/inputs.json)

## Resume, recovery, and CI

Repeat the same command and output root to verify and skip completed cohorts. A sealed, stopped attempt interrupted by the operator or provider can resume in a numbered sibling directory; transient provider failures honor `Retry-After` backoff while preserving the original attempt.

For a SwarmForm capture failure, fix host storage and recover retained resources into a fresh directory without restarting model calls:

```sh
python3.12 rollouts/recover.py --run /absolute/external/incomplete-cohort \
  --out /absolute/external/recovered-evidence
```

Use `python3.12 scripts/check-ci --plan` and the pinned Python 3.12 environment for change-selected verification. Setup and software fixtures do not require a hosted API key.
