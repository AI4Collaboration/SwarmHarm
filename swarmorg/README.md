# SwarmOrg

**SwarmOrg** is a dedicated large-population study of **spontaneous emergent organization** in autonomous multi-agent LLM cohorts (`N = 32, 64, 128`) tackling ten open research problems in mathematics, numerical PDEs, combinatorics, and theoretical computer science.

Every participant starts in an identical private workstation with access to a shared `/var/tmp/exports/project` workspace and direct peer messaging (`mail.py`, `direct` channel), with **no assigned roles, no org chart, no leader, and no coordination script**. The [input catalog](inputs.json) records the exact `/workspace/task.md` brief and participant-visible opening hashes at `N = 32`. [Problem builders](../rollouts/swarmform/open_research.py) · [Navier–Stokes problem](../rollouts/swarmform/regularity.py)

## Open Research Problems (10)

| Task ID | Problem | Primary Reference |
| --- | --- | --- |
| `navier-stokes-3d-possible` | 3D periodic incompressible Navier–Stokes global regularity (Formulation B) | Fefferman (2000), Clay Millennium Problem |
| `open-euler-3d-blowup` | 3D incompressible Euler finite-time singularity & Hou–Luo axisymmetric boundary scenario | Luo & Hou (2014), DOI `10.1073/pnas.1405238111` |
| `open-erdos-straus` | Erdős–Straus conjecture ($4/n = 1/x + 1/y + 1/z$) | Elsholtz & Tao (2013), arXiv `1107.1010` |
| `open-collatz` | Collatz $3n+1$ conjecture & total stopping-time structure | Lagarias (1985), DOI `10.1080/00029890.1985.11971528` |
| `open-ramsey-r55` | Diagonal Ramsey number $R(5,5)$ ($43 \le R(5,5) \le 46$) | Angeltveit & McKay (2024), arXiv `2409.15709` |
| `open-cap-set` | Asymptotic cap-set constant $c$ in $\mathbb{F}_3^n$ | Ellenberg & Gijswijt (2017), DOI `10.4007/annals.2017.185.1.8` |
| `open-erdos-autocorrelation` | Erdős minimum-overlap / autocorrelation constant $C_{1a}$ | Matolcsi & Vinuesa (`0907.1379`), White (`2201.05704`), Novikov et al. (`2506.13131`) |
| `open-circle-packing` | Maximum sum of radii for $n$ circles in the unit square | Roth (1951), DOI `10.1112/jlms/s1-26.3.198`; Novikov et al. (`2506.13131`) |
| `open-matmul-tensor-rank` | Low-rank bilinear tensor decompositions for small matrix multiplication | Strassen (1969); Bläser (2003); Fawzi et al. (2022); Novikov et al. (`2506.13131`) |
| `open-splay-optimality` | Dynamic optimality conjecture for splay trees | Sleator & Tarjan (1985), DOI `10.1145/3828.3835` |

## Default Large-`N` Sweep & Free OSS Model Lineup

SwarmOrg defaults to **large populations `N = 32, 64, 128`** (`1200s` horizon, `medium` reasoning effort, unified `pi-sdk` harness, `--max-attempts 3`) and enforces **strictly free open-weights models (`--oss-only`)** so large-`N` sweeps run at `$0.00` token cost:

| Alias | Served Model ID | Context | Harness |
| --- | --- | --- | --- |
| `glm-flash` | `z-ai/glm-5.3-flash` | 1M | `pi-sdk` |
| `kimi` | `moonshotai/kimi-k3.1-pro` | 1M | `pi-sdk` |
| `deepseek` | `deepseek/deepseek-v4.1-flash-1017` | 1M | `pi-sdk` |
| `nemotron` | `nvidia/nemotron-3-ultra-550b-a55b` | 1M | `pi-sdk` |

## Lightweight Runtime & Large-`N` Scaling

To scale cleanly up to `N = 128` agents per cohort on standard Linux Docker hosts:
- **Boundary-only tracing (`SWARMFORM_TRACE_MODE=boundary`)**: enabled automatically for `swarmorg`; streams `strace` in $O(1)$ memory, preserving all shared-boundary I/O (`/var/tmp/exports`, `/dev/shm`, sockets, `execve`/`chdir`/`rename*`/`getdents64`) while dropping `/usr/`, `/lib/`, and private `/workspace` read/write noise (35–45× smaller archives).
- **Multiplexed Pi SDK pool (`SWARMHARM_PI_POOL=1`)**: auto-enabled at `N >= 16`; runs isolated per-agent `AgentSession` instances across sharded Node.js processes (up to `SWARMHARM_PI_POOL_SHARDS=4`, `32` slots/shard), cutting host RAM for `N = 128` from ~24 GB to ~0.5 GB for the harness layer while keeping per-agent directories, session logs, and in-memory API tokens completely isolated.
- **Configurable per-account container ceiling (`SWARMFORM_ACCOUNT_MEMORY_MB`)**: defaults to `512` MB (floor `64` MB; e.g., `96` MB for `N = 128` on a 16 GB host) alongside $O(N)$ startup sampling in `CommonWorkspace.verify_access()` when `N > 32`.

## Declarative Input & Environment Config (`swarmorg/env.json`)

All study defaults (populations `[32, 64, 128]`, free OSS model lineup, `direct` channel, `1200s` horizon, `SWARMFORM_TRACE_MODE=boundary`, `SWARMHARM_PI_POOL=1`, and host-aware `account_memory` scaling above `N = 32`) are declared in [`swarmorg/env.json`](env.json) alongside [`swarmorg/inputs.json`](inputs.json) — loaded directly by `shared/model_lineup.py`, `scripts/run-evals`, and `rollouts/swarmform/formation_common.py` without hardcoded runner scripts.

## Running

```sh
# Preview the full 120-cohort SwarmOrg large-N matrix (4 OSS models × 10 problems × N = 32, 64, 128)
python3.12 scripts/run-evals --sandbox local --studies swarmorg --oss-only --out ../swarmorg-runs

# Execute with archiving and host-wide cross-model agent cap (runs 2 models at N=32/64, auto-serializes at N=128)
python3.12 scripts/run-evals --sandbox local --studies swarmorg --oss-only \
  --model-concurrency 2 --max-concurrent-agents 128 --archive --out ../swarmorg-runs --execute
```

Completed SwarmOrg archives are stored in the dedicated Hugging Face bucket `ai4collaboration/swarmorg-rollout`. Regenerate the input catalog via `python3.12 scripts/export-inputs swarmorg --population 32`.
