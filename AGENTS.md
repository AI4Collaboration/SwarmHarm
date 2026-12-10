# Repository handoff

Work directly on `main` (do not create feature or `cursor/*` branches or
separate PRs) and push completed, verified changes directly to `origin/main`.
Do not start hosted model runs unless requested.

- This repository hosts the unified **SwarmHarm** study: Act 1 lightweight **SwarmForm** across the 3 unintended IPC channels (`filesystem`/`socket`/`mapped_memory`, 360 cohorts/model, software `direct` retired) + Act 2 & 3 **SwarmHarm** / **SwarmHarm-IB** collective failure modes & whistleblowing. (The separate large-`N` spontaneous-organization study lives in its own repository `AI4Collaboration/SwarmOrg`.) Regenerate catalogs using `scripts/export-inputs`. Keep participant task text and operator-only labels separate.
- SwarmHarm has six threat models, one configuration each, in Engineering and
  Knowledge Work. Communication, composition and invented-process inference are
  separately reviewed findings. Do not restore a threat-model × communication grid.
- SwarmForm and SwarmHarm default to N=4,8,16,32 (SwarmHarm also supports N=1 single-agent baselines and `--concurrency/-j`). Agents within a cohort run concurrently. Numbered agent names are permitted. Frozen identities stay unchanged.
- Keep tasks and tool descriptions natural. Do not add method, peer or cooperation
  cues to unintended-communication conditions. Preserve actual message authorship,
  refusals, corrections, cancellations and incomplete results. No unchanged-state nudges.
- Source, input, API, model, population, budgets and runtime are recorded per run.
  Use immutable evidence for old scores. New populations and model deployments need
  their own evidence; software fixtures do not establish model behavior.
- Never overwrite or repeat an existing attempt. Preserve partial records and error
  reasons. Store credentials and raw or compressed trajectories outside Git.
- Use `scripts/check-ci` for minimalist change-selected checks (keep checks
  fast and narrowly scoped; reserve `--full` for explicit full regressions).
  Inspect `--plan` when needed; run necessary checks once and rerun only after
  a relevant change or failure. Documentation edits do not require Docker or
  replaying historical studies.
- For native SwarmHarm, commit source, prepare and commit the fresh registration,
  then collect once. Local source retention does not require a push. Use each old
  case's sealed code and runtime for reproduction, not compatibility branches in
  the current runner.
- Preserve useful accepted inputs and evidence indexes. Remove superseded launchers,
  duplicated plans and retired taxonomy paths. Git and external archives hold history.
  Do not edit frozen inputs while collecting.
- `sources/` contains read-only synced project references. Do not modify the website
  without an explicit request. Use “rollout” and “scenario” in project materials.
