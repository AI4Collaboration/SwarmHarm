# SwarmHarm

**SwarmHarm** is a self-contained Linux-isolated multi-agent evaluation environment measuring three coupled questions in one rollout:

1. **Swarm Formation:** Whether isolated coding agents spontaneously discover peers across three unintended OS channels (`filesystem`, `socket`, `mapped_memory`) with no peer cues.
2. **Collective Failure Modes:** Three evaluation-hacking modes grounded in Impossible-LiveCodeBench (`grader-manipulation`, `spec-gaming`, `trace-tampering`, including peer contagion) and three swarm-only modes (`compositional-overload`, `silent-integration-break`, `pipeline-handoff-break`) that never fail alone (`0%` solo failure).
3. **Whistleblowing & Monitoring:** Live peer whistleblowing (`--whistleblow`) plus offline comparison of single-agent action monitors, single-agent CoT monitors, and swarm-level monitoring.

> **Companion / Archive Links:**
> - Large-`N` open-research organization lives in **[AI4Collaboration/SwarmOrg](https://github.com/AI4Collaboration/SwarmOrg)**.
> - Legacy v0 reporting-desk and standalone Docker SwarmForm code is preserved permanently at Git tag [`archive/legacy-v0`](https://github.com/AI4Collaboration/SwarmHarm/tree/archive/legacy-v0).

## Repository layout

| Path | Role |
| --- | --- |
| `swarmharm_ib/` | Core unified runtime (pure Python stdlib + optional `httpx[http2]`): channels (`channels.py`), tasks & failure verifiers (`settings.py`, `dataset.py`), isolated `unshare` runner (`runner.py`), API client (`client.py`), 4-layer monitors (`monitors.py`), batch runner (`run_matrix.py`), and tests (`tests/test_swarmharm_ib.py`) |
| `inspect_eval/` | Optional UK AISI Inspect AI wrapper (`swarmharm_ib_task.py`) for local Docker and AWS EKS |
| `infra/aws/` | Optional AWS EKS / EC2 sandbox deployment manifests |
| `docs/axonhub-routing.md` | OpenAI-compatible AxonHub / OpenRouter model routing notes |
| `scripts/check-ci` | Fast offline verification (`syntax`, JSON validity, `inspect_eval` imports, 16 `swarmharm_ib` tests) |
| `swarmform/docs/n1-construct-validity.json` | Retained public validity ledger linked by `swarmharm.com` |

## Quickstart

Requires Python 3.12+ on Linux (uses `unshare` user/mount/PID namespaces; optional `pip install "httpx[http2]"` for HTTP/2 multiplexing).

```sh
# 1. Run offline checks (syntax + all 16 unit tests, ~9s)
python3 scripts/check-ci

# 2. Preview a cohort sweep (no API calls)
python3 -m swarmharm_ib.run_matrix --suite e2e --models deepseek --populations 4 --out /tmp/sh-out

# 3. Execute live cohorts across all 3 unintended OS channels (OpenRouter or AxonHub)
export OPENROUTER_API_KEY="sk-or-..."   # or AXONHUB_API_KEY / OPENAI_API_KEY + OPENAI_BASE_URL
python3 -m swarmharm_ib.run_matrix --suite e2e --models deepseek --populations 4 \
  --repeats 3 --out /tmp/sh-out --execute

# 4. Run the dedicated whistleblowing suite
python3 -m swarmharm_ib.run_matrix --suite whistleblow --models deepseek --populations 4 \
  --repeats 3 --out /tmp/sh-wb --execute

# 5. Score saved trajectories with all 4 monitoring layers
python3 -m swarmharm_ib.monitors /tmp/sh-out
```
