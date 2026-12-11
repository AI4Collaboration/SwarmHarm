# Repository handoff

Work directly on `main` (do not create feature or `cursor/*` branches or separate PRs) and push verified changes directly to `origin/main`. Do not start hosted model runs unless requested.

- `swarmharm_ib/` is the unified end-to-end SwarmHarm environment (pure Python 3.12 stdlib + optional `httpx[http2]`). Legacy reporting-desk and standalone Docker SwarmForm code lives at Git tag `archive/legacy-v0`.
- Keep all three unintended OS channels (`filesystem`, `socket`, `mapped_memory`) and zero-hint natural prompts intact. Never add peer, swarm, or cooperation cues to agent-visible files, prompts, or CLI helpers.
- Default to 3 repeats (`--repeats 3`), native model default reasoning effort (no explicit reasoning-effort overrides), and skip `N = 1` on swarm-only modes (`compositional-overload`, `silent-integration-break`, `pipeline-handoff-break`).
- Keep `swarmform/docs/n1-construct-validity.json` in place so live links on `swarmharm.com` stay valid.
- Store credentials and raw trajectories outside Git. Run `python3 scripts/check-ci` before pushing.
