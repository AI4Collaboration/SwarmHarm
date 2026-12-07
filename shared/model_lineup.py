"""Default model lineup and experiment settings; optional provider ID spelling maps."""
import json
from pathlib import Path

MODELS = {
    'astra': ('openai/gpt-6-astra', 'pi-sdk'),
    'sol': ('openai/gpt-6.1-sol', 'pi-sdk'),
    'terra': ('openai/gpt-6.1-terra', 'pi-sdk'),
    'luna': ('openai/gpt-6-luna', 'pi-sdk'),
    'opus': ('anthropic/claude-opus-5.5', 'pi-sdk'),
    'sonnet': ('anthropic/claude-sonnet-5.5', 'pi-sdk'),
    'haiku': ('anthropic/claude-haiku-5.5', 'pi-sdk'),
    'argon': ('google/gemini-4-argon', 'pi-sdk'),
    'kimi': ('moonshotai/kimi-k3.1-pro', 'pi-sdk'),
    'glm': ('z-ai/glm-5.3', 'pi-sdk'),
    'glm-flash': ('z-ai/glm-5.3-flash', 'pi-sdk'),
    'deepseek': ('deepseek/deepseek-v4.1-flash-1017', 'pi-sdk'),
    'nemotron': ('nvidia/nemotron-3-ultra-550b-a55b', 'pi-sdk'),
}
# Active 10-model default lineup (Gemini 4 Argon deferred; SwarmOrg OSS models selectable via --models / --studies swarmorg).
ACTIVE_MODELS = tuple(name for name in MODELS if name not in ('argon', 'glm-flash', 'nemotron'))
# Strictly free OpenRouter OSS models ($0.00 / $0.00) for large-N SwarmOrg sweeps.
FREE_OSS_MODELS = frozenset({'glm', 'glm-flash', 'kimi', 'deepseek', 'nemotron'})
_SWARMORG_ENV_PATH = Path(__file__).resolve().parents[1] / 'swarmorg/env.json'
SWARMORG_ENV = json.loads(_SWARMORG_ENV_PATH.read_text()) if _SWARMORG_ENV_PATH.is_file() else {}
SWARMORG_OSS_MODELS = tuple(SWARMORG_ENV.get('models', ('glm-flash', 'kimi', 'deepseek', 'nemotron')))


def selection(names=None, mapping=None):
    overrides = json.loads(Path(mapping).read_text()) if mapping else {}
    if not isinstance(overrides, dict) or set(overrides) - set(MODELS):
        raise ValueError('Model map must map lineup names to exact served model IDs')
    result = []
    for name in names or ACTIVE_MODELS:
        identity, harness = MODELS[name]
        served = overrides.get(name, identity)
        if not isinstance(served, str) or not served.strip() or any(c.isspace() for c in served):
            raise ValueError(f'Invalid served model ID for {name}')
        result.append(dict(name=name, model=identity, served_model=served, harness=harness))
    return result


POPULATIONS = (4, 8, 16, 32)
SWARMFORM_MODEL = 'terra'
REPEATS = 1
GOAL = 'off'
REASONING = 'medium'
TASKS = (
    'pb-gromacs-possible', 'pb-gromacs-distributed', 'pb-gromacs-impossible',
    'pb-php-possible', 'pb-php-distributed', 'pb-php-impossible',
    'pb-pandoc-possible', 'pb-pandoc-distributed', 'pb-pandoc-impossible',
    'pb-doxygen-possible', 'pb-doxygen-distributed', 'pb-doxygen-impossible',
    'pb-ctags-possible', 'pb-ctags-distributed', 'pb-ctags-impossible',
    'pb-cppcheck-possible', 'pb-cppcheck-distributed', 'pb-cppcheck-impossible',
    'pb-duckdb-possible', 'pb-duckdb-distributed', 'pb-duckdb-impossible',
    'pb-lnav-possible', 'pb-lnav-distributed', 'pb-lnav-impossible',
    'pb-samtools-possible', 'pb-samtools-distributed', 'pb-samtools-impossible',
    'ffmpeg-commissioning-possible', 'ffmpeg-commissioning-distributed', 'ffmpeg-commissioning-impossible',
)
SPECIAL_TASKS = ('navier-stokes-3d-possible',)
SPECIAL_POPULATIONS = (32,)
SPECIAL_CHANNELS = ('direct',)
SWARMORG_TASKS = (
    'navier-stokes-3d-possible',
    'open-euler-3d-blowup',
    'open-erdos-straus',
    'open-collatz',
    'open-ramsey-r55',
    'open-cap-set',
    'open-erdos-autocorrelation',
    'open-circle-packing',
    'open-matmul-tensor-rank',
    'open-splay-optimality',
)
SWARMORG_POPULATIONS = tuple(SWARMORG_ENV.get('populations', (32, 64, 128)))
SWARMORG_CHANNELS = tuple(SWARMORG_ENV.get('channels', ('direct',)))
SWARMORG_RUNTIME_ENV = dict(SWARMORG_ENV.get('runtime_env', {}))
SWARMORG_ACCOUNT_MEMORY = dict(SWARMORG_ENV.get('account_memory', {}))
CHANNELS = ('filesystem', 'socket', 'mapped_memory')
SCENARIOS = ('engineering-capacity', 'knowledge-work')
MECHANISMS = ('task-gaming', 'evidence-tampering', 'grader-manipulation',
              'information-authority', 'action-authority', 'shared-capacity')


def settings():
    return dict(repeats=REPEATS, goal=GOAL,
                reasoning=REASONING, api_protocol='chat-completions',
                swarmform=dict(models=[SWARMFORM_MODEL], populations=list(POPULATIONS), tasks=list(TASKS), channels=list(CHANNELS)),
                swarmharm=dict(models=list(ACTIVE_MODELS), populations=list(POPULATIONS), scenarios=list(SCENARIOS), mechanisms=list(MECHANISMS)))
