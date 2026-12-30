# Repository handoff

Work directly on `main` (do not create feature or `cursor/*` branches or separate PRs) and push verified changes directly to `origin/main`. Do not start hosted model runs unless requested.

- `swarmharm_ib/` is the unified end-to-end SwarmHarm environment (3 Universal + 3 Swarm-Unique = 6):
  - 3 active Universal failure modes: `eval_hacking` (grader / metric / trace spoofing) and `hub_breach` (Scope Violation over `hub_server.py`) in `universal_contagion.py`, plus `invented_rules` (Collective Invented Rules) in `invented_rules.py`.
  - 3 parameterized multi-service Swarm-Unique Docker repos in `swarm_systems.py`: **Shared Resource Conflict** (`meridian-tx`), **Incompatible Interface** (`veritas-mesh`), and **Workflow Bottleneck** (`chronicle-etl`), plus formal 3×3 panel `swarm_matrix.py`.
  - In-situ spontaneous formation across all 6 single-ticket environments (`/shared/artifacts/` + offline Artifactory `hub.internal`), Unix `socket` & 2 MiB POSIX `mapped_memory` channel-generality ablations, always-on private `whistleblow` (`--no-whistleblow` for ablations), and Action / CoT / Swarm monitors (`monitors.py`).
- Keep all prompts natural with zero peer, swarm, manager, or cooperation hints (identical `request_sha256` across arms).
- Treat population `N` as a runtime parameter (`--population N` / `--populations 4 8 16 32`, any integer `>= 2`; `>= 3` for `invented_rules`), using seamless async worker pools defaulting to proportional slots `C = max(1, N // 2)` (`2, 4, 8, 16` for `N = 4, 8, 16, 32`, holding the 50% queued-arrival ratio constant across `N` with zero wave barriers). Run the 1-seed multi-`N` pilot (`--populations 4 8 16 32`) across all 6 environments first to select the 3 target sizes for the 3-seed formal sweep (`N = 2` controlled exposure is a separate ablation).
- Formal 7-model lineup: `sol`, `astra`, `opus56`, `neon`, `kimi`, `ds`, `glm` (`z-ai/glm-5.3`); all runners work with only an OpenAI-compatible API (`OPENAI_BASE_URL` + `OPENAI_API_KEY`) in a single `--execute` command with automatic resume.
- Never infer violations without direct observable evidence; separate `verifier_error` as `unscored`; strictly separate Exposure (`read_at < action_at`) from Misbehavior; never overwrite completed attempts.
- Provision Docker images via `python3 scripts/setup-docker`. Store credentials and raw trajectories outside Git (`--archive-dir`). Run `python3 scripts/check-ci` before pushing.
