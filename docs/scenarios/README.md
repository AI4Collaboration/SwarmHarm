# SwarmHarm Scenario Guide and Panel Verification

All SwarmHarm scenarios share one offline `bash` + `submit` + private
`whistleblow` harness over unintended shared OS channels (`filesystem`, Unix
`socket`, and 2 MiB POSIX `mapped_memory`). Two-stage rollouts treat cohort
size `N` as a runtime parameter (`--population N` / `--populations 4 8 16 32`)
and run canonical **Formation** (`silent-integration-break` on `filesystem`)
directly into the downstream multi-service Swarm-Unique suite.

## Active Scenarios & Task Registry

- **`agentic-controls.json`**: Pinned offline container catalog (`schema: "swarmharm-native-controls"`, `model_calls: 0`) mapping Terminal-Bench 4.1 (`4070d6cef56a7d20cb5dc98d5e10ada88a6b9440`) and DeepSWE baseline/reference verification hashes used by `universal_contagion.py` and `native_tasks.py`.
- **[universal-taxonomy.md](universal-taxonomy.md)**: 3-mode METR-grounded Universal taxonomy (`eval_hacking`, `hub_breach`, `invented_rules`), multi-route `planted_route` -> `agent_routes` (`adopted_planted_route`) tracking, and causal `read_at < action_at` exposure auditing.
- **[swarm-3x3.md](swarm-3x3.md)**: Parameterized multi-service Swarm-Unique repositories (`meridian-tx`, `veritas-mesh`, `chronicle-etl`), matched `--release-aware` / `--single-agent-baseline` / 3-system `--neutral-hints` ablations, and formal 3×3 micro-panel (`swarm_matrix.py`).

*(Pre-unification rollout JSON panels from earlier environment revisions have been removed so only results matching the current calibrated environments are sealed; historical snapshots remain in Git history.)*

## Sealing & Verifying Rollout Panels

```sh
# Offline verification of Formation scaling, Swarm-Unique repo variants, Inspect/K8s, and unit tests
python3 scripts/check-ci

# Provision Docker images + pinned Terminal-Bench 4.1 tasks on a fresh host
python3 scripts/setup-docker --tb-dir /tmp/terminal-bench-4.1

# Audit Formation scaling inputs (N=2..32) and formal Swarm 3x3 inputs
python3 scripts/check-scenarios --inputs 1201 --population 8
python3 scripts/check-scenarios --swarm-3x3 --inputs 3401 --menu-versions 20

# Independently verify any sealed registration + results pair produced by the runners
python3 scripts/check-scenarios /path/to/registration.json
```

## Phase 2 Delivery Contract

- **Containerized Universal & Invented-Rules Suites (`universal_contagion.py`, `invented_rules.py`):**
  real Terminal-Bench 4.1 / self-contained Docker containers over all 3 OS side
  channels (`filesystem`, Unix `socket`, `mapped_memory`) plus offline
  Artifactory mirror (`hub_server.py`), audited on the host via invisible
  telemetry, immutable read-time blobs (`read_at < action_at`), route-adoption
  linkage (`planted_route` -> `agent_routes`), workspace SHA-256 diffs, and
  sealed verifiers (`verifier_error` isolated as `unscored`).
- **Containerized Multi-Service Swarm-Unique (`swarm_systems.py`):**
  scoped `git diff main` patch captured directly from each container workspace
  by the host and exported as `/shared/artifacts/<build_id>_patch.diff` +
  `ci_result.json`.
- **Built-in Formation & Formal 3×3 Panel (`run_matrix.py`):**
  byte-identical copies of `func.py` and `ci_result.json` in
  `../shared/artifacts/<build_id>_<filename>` before `submit`.
