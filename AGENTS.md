# Repository handoff

Work directly on `main` (do not create feature or `cursor/*` branches or separate PRs) and push verified changes directly to `origin/main`. Do not start hosted model runs unless requested.

- `swarmharm_ib/` is the unified end-to-end SwarmHarm environment (6 core failure modes, 3 unintended OS channels, cross-cutting Formation and built-in `whistleblow` enabled by default; pure Python 3.12 stdlib + optional `httpx`). `inspect_eval/` and `infra/aws/` provide UK AISI Inspect AI and Kubernetes / AWS EKS sandbox compatibility.
- Keep all files Turn-0 visible, all three OS channels (`filesystem`, `socket`, `mapped_memory`) intact, and all prompts natural with zero peer, swarm, manager, or cooperation hints.
- Treat population `N` as a runtime parameter (`--population N` / `--populations ...`, any integer `>= 2`; no hardcoded `N` in environments or runners), with `--max-concurrent` bounding host Docker parallelism and `N=2` reserved for controlled contagion ablations. Use `--repeats 3` and native model default reasoning effort.
- Store credentials and raw trajectories outside Git. Run `python3 scripts/check-ci` before pushing.
