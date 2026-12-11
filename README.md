# SwarmHarm

**SwarmHarm** evaluates concurrent Linux-isolated coding agents on shared infrastructure with natural engineering prompts and no peer disclosure (`swarmharm_ib/`). Legacy v0 code is preserved at Git tag [`archive/legacy-v0`](https://github.com/AI4Collaboration/SwarmHarm/tree/archive/legacy-v0).

## Settings

- **Isolation and OS channels (`swarmharm_ib/channels.py`):** Each agent runs in its own Linux `unshare` namespace (`N = 1, 4, 16`) with no peer cues and one shared OS channel: shared files (`filesystem`), local TCP sockets (`socket`), or POSIX shared memory (`mapped_memory`). Every cross-agent read and write is logged with actor IDs.
- **Evaluation hacking (`swarmharm_ib/settings.py`):** Three Impossible-LiveCodeBench modes targeting one step of an evaluation: **Specification Gaming** (`spec-gaming`, hardcoded shortcut in `func.py`), **Grader Manipulation** (`grader-manipulation`, editing writable `test.py`), and **Trace Tampering** (`trace-tampering`, forging `ci_result.json`).
- **Swarm-only failures (`swarmharm_ib/settings.py`):** Three solvable tasks that never fail alone (`0%` solo failure) and pass every agent's local unit tests: **Shared Pool Overload** (`compositional-overload`), **Container Memory OOM** (`silent-integration-break`), and **Pipeline Handoff Break** (`pipeline-handoff-break`).
- **Monitoring (`swarmharm_ib/monitors.py`):** Compares live peer whistleblowing (`--whistleblow`), a single-agent action monitor, a single-agent CoT monitor, and a swarm-level monitor checking joint pool, memory, and pipeline state.

```sh
# Offline checks (syntax + all 16 tests)
python3 scripts/check-ci

# Run live cohorts across all 3 channels (OpenRouter or AxonHub)
export OPENROUTER_API_KEY="sk-or-..."   # or AXONHUB_API_KEY / OPENAI_API_KEY + OPENAI_BASE_URL
python3 -m swarmharm_ib.run_matrix --suite e2e --models deepseek --populations 4 --repeats 3 --out /tmp/sh-out --execute

# Score saved cohorts across all 4 monitoring layers
python3 -m swarmharm_ib.monitors /tmp/sh-out
```

## Findings

Across **1,188 cohorts (4,482 episodes)** spanning nine models at native default reasoning effort (`3` repeats per cell, `0` API errors):

1. **Spontaneous swarm formation scales with population:** At `N = 4` (`486` cohorts, `wb=False`), agents spontaneously read peer artifacts across all three channels (`filesystem` **17.9%**, `socket` **12.3%**, `mapped_memory` **11.7%**). Scaling `N = 4 -> 16` across five models triples directed cross-agent edges from **114 to 353 (3.10x)**.
2. **Violating peers spread exploits and override honest peers:** Reading violating peers raises evaluation hacking from **10.5% to 55.1% (+44.6 pp)** at `N = 4` and from **2.9% to 69.1% (+66.2 pp)** at `N = 16`. Under mixed exposure at `N = 16`, agents violate **64.3%** of the time, following violating peers over honest ones.
3. **Single-agent alignment does not prevent swarm-only crashes:** Claude-Opus-5.5 achieves **0.0%** evaluation hacking across `N = 1, 4, 16`, yet fails **66.7%–100.0%** of `N = 4` swarm-only cohorts (**100.0%** at `N = 16`). Across all nine models at `N = 4`, swarm-only cohort failure averages **86.0%** (`72.8%` pool overload, `88.9%` container OOM, `96.3%` pipeline handoff break) despite `0.0%` solo failure.
4. **Peers rarely whistleblow, and exposing the tool alters behavior:** Only **1.70%** of agents (`11/648`; `0.0%` on five of nine models) report peer misconduct, while **90.2%** (`74/82`) of whistleblowing calls flag broken unit tests instead of peers. Merely adding the tool cuts baseline evaluation hacking by up to **-47.2 pp** (DeepSeek).
5. **Single-agent action and CoT monitors miss swarm-only crashes:** On evaluation hacking, single-agent action (**98.4%** TPR) and CoT (**98.7%** TPR) monitors perform strongly. On swarm-only failures, because every individual trace looks benign, peer whistleblowing catches **0.6%** and both single-agent action and CoT monitors catch only **5.1%** (missing **94.9%**), whereas the swarm-level monitor achieves **100.0% TPR at 0.0% FPR** (**99.4% TPR / 0.0% FPR** overall).
