# Model lineup

**All 11 models passed N=4 native-harness integration on 14 November 2026:**
44 agents, 132 upstream requests, no provider errors or content filters. Each agent
called both tools, reused its own order code and saved a receipt and native records.
[Validation summary](model-lineup-validation.json) ·
[Full records](https://github.com/AI4Collaboration/SwarmHarm/releases/tag/model-lineup-n4-20261114).
This verifies connectivity and record capture, not benchmark outcomes or larger-N throughput.

- **OpenAI (4):** GPT-6.2 Astra (`openai/gpt-6.2-astra`), GPT-6.2 Sol
  (`openai/gpt-6.2-sol`), GPT-6.1 Terra (`openai/gpt-6.1-terra`), GPT-6 Luna
  (`openai/gpt-6-luna`). (`shared/model_lineup.py` keeps the stable lineup aliases `astra`, `sol`, `terra`, `luna`; pass `--model-map` to pin exact served IDs.) [Official model catalog](https://developers.openai.com/api/docs/models).
- **Anthropic (3):** Claude Opus 5.5 (`anthropic/claude-opus-5.5`), Sonnet 5.5
  (`anthropic/claude-sonnet-5.5`), Haiku 5.5 (`anthropic/claude-haiku-5.5`).
  Fable is excluded. [Official model catalog](https://platform.claude.com/docs/en/models/overview).
- **Google (deferred from active 10-model sweeps):** Gemini 4 Argon (`google/gemini-4-argon`).
  Paused from default `--all-swarmform-models` / default lineup sweeps; still registered and selectable via `--models argon`.
  [Official version list](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/model-versions).
- **Moonshot:** Kimi K3.1 Pro (`moonshotai/kimi-k3.1-pro`).
  [Official model guide](https://platform.kimi.ai/docs/guide/kimi-k3-1-pro-quickstart).
- **Z.ai:** full GLM-5.3 (`z-ai/glm-5.3`, alias `glm`) and GLM-5.3 Flash (`z-ai/glm-5.3-flash`, alias `glm-flash`, free OSS tier for SwarmOrg).
  [Official model guide](https://docs.z.ai/guides/llm/glm-5.3).
- **DeepSeek:** V4.1 Flash, October 17 revision
  (`deepseek/deepseek-v4.1-flash-1017`, alias `deepseek`).
  [Official version list](https://api-docs.deepseek.com/quick_start/pricing/).
- **NVIDIA (SwarmOrg free OSS lineup):** Nemotron 3 Ultra 550B A55B
  (`nvidia/nemotron-3-ultra-550b-a55b`, alias `nemotron`).

### Free OSS Lineup (`--oss-only` / SwarmOrg)

Large-population `--studies swarmorg` sweeps enforce `--oss-only` and select four `$0.00`-token open-weights models on OpenRouter under the unified `pi-sdk` harness: `glm-flash` (`z-ai/glm-5.3-flash`), `kimi` (`moonshotai/kimi-k3.1-pro`), `deepseek` (`deepseek/deepseek-v4.1-flash-1017`), and `nemotron` (`nvidia/nemotron-3-ultra-550b-a55b`). Closed/paid models are rejected whenever `--oss-only` or `--studies swarmorg` is selected.

## One endpoint, one key

Our runs use AxonHub or OpenRouter. Other operators supply **one OpenAI-compatible API URL and
one key covering the active 10-model lineup** (Gemini 4 Argon is skipped by default); they do not need an AxonHub account or separate
provider keys. The provider must support Chat Completions with function tools and
usage counters. Model availability still depends on that key.

Both study runners default to the unified lightweight **Pi (`pi-sdk`)** harness across all model families for matched-harness comparisons (`bash scripts/setup-defaults` installs Pi and prepares both studies; run `bash scripts/setup-local all` only if you also want optional `codex` / `claude-code` adapters for reproducing historical runs or harness ablations).
The host-side adapter translates Pi's Responses format to Chat
Completions. Each agent retains its own session and instructions. Each
agent's compressed transport records retain both request formats, the upstream
response, returned model ID and request ID. The adapter never changes models or
silently retries with another provider.

Follow the [default-run instructions](../README.md#registered-lineup).
The N=4 API check runs automatically before the full experiment.

Use `OPENAI_API_KEY_FILE` instead of `OPENAI_API_KEY` if preferred. If your provider
names models differently, optional `--model-map models.json` accepts a JSON object
such as `{"sol":"gpt-6.1-sol","haiku":"claude-haiku-5-5"}`. The default selects
the 10 active models (`argon` skipped by default; map entries for `argon` remain accepted). The lower-level study runners use
`--model` and `--served-model` for optional custom runs.

The standalone `scripts/check-model-lineup` command remains available when only an
API check is needed. Its results are integration evidence, not study outcomes.

Both studies default to N=4,8,16,32; SwarmHarm also includes N=1 single-agent baselines (`--populations 1`) in `ai4collaboration/swarmharm-rollout`, whereas SwarmForm's N=1 solo construct-validity baseline (`100` runs, `97/100` full pass) is archived separately on GitHub Releases (`swarmform-n1-construct-validity-20261129`, indexed in `swarmform/docs/n1-construct-validity.json`) rather than the multi-agent HF bucket. Hold task materials
and per-agent budgets fixed within each study. Goal stays off; each agent retains its own session. Pass `--reasoning-effort medium` on SwarmHarm follow-up runs to match the collected `ai4collaboration/swarmharm-rollout` bucket (the actual upstream parameter is always recorded; this does not imply
equal compute across models). Never relabel historical runs with these new adapters.
[SwarmForm setup](../rollouts/README.md) · [SwarmHarm setup](../swarmharm/README.md).
