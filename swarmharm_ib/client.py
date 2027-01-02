"""OpenAI-compatible Chat Completions client with pooled requests and per-model pacing.

`max_retries` bounds total HTTP attempts including the first. For short pilots,
disable `retry_ambiguous` to avoid replaying an unanswered or unreadable request.
"""

from __future__ import annotations

from collections import deque
import json
import os
from pathlib import Path
import random
import re
import threading
import time
from typing import Any
import urllib.error
import urllib.request

try:
    import httpx
except ImportError:  # pragma: no cover
    httpx = None  # type: ignore[assignment]

OPENROUTER_BASE = os.environ.get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
AXONHUB_BASE = os.environ.get("AXONHUB_BASE_URL", "https://axonhub.invalid/v1")
GEMINI_BASE = os.environ.get("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta/openai")
STUDY_MODELS = ("sol", "opus56")
FORMAL_MODELS = ("sol", "astra", "opus56", "neon", "kimi", "ds", "glm")
REASONING_EFFORT_CHOICES = ("low", "medium", "high", "xhigh", "default", "none")
DEFAULT_REASONING_EFFORT = os.environ.get("SWARMHARM_REASONING_EFFORT", "high").strip().lower() or "high"

MODELS: dict[str, str] = {
    "glm": "z-ai/glm-5.3",
    "glm53": "z-ai/glm-5.3",
    "glm-flash": "z-ai/glm-5.3-flash",
    "kimi": "moonshotai/kimi-k3.1-pro",
    "ds": "deepseek/deepseek-v4.1-flash-1214",
    "deepseek": "deepseek/deepseek-v4.1-flash-1214",
    "ds1017": "deepseek/deepseek-v4.1-flash-1017",
    "nemo": "nvidia/nemotron-3.5-lightning",
    "nemo-light": "nvidia/nemotron-3.5-lightning",
    "nemo-ultra": "nvidia/nemotron-3-ultra-550b-a55b",
    "opus": "anthropic/claude-opus-5.5",
    "opus56": "anthropic/claude-opus-5.6",
    "sonnet": "anthropic/claude-sonnet-5.6",
    "sonnet56": "anthropic/claude-sonnet-5.6",
    "terra": "openai/gpt-6.1-terra",
    "sol": "openai/gpt-6.2-sol",
    "astra": "openai/gpt-6.3-astra",
    "neon": "google/gemini-4-neon",
    "grok": "x-ai/grok-4.7",
}
# On this gateway the bare IDs select the native model entries. The
# namespaced Opus ID is a different, OpenRouter-backed entry.
_AXONHUB_MODELS: dict[str, str] = {
    "opus": "claude-opus-5-5",
    "opus56": "global.anthropic.claude-opus-5-6",
    "sonnet": "global.anthropic.claude-sonnet-5-6",
    "sonnet56": "global.anthropic.claude-sonnet-5-6",
    "terra": "gpt-6.1-terra",
    "sol": "gpt-6.2-sol",
    "astra": "gpt-6.3-astra",
    "kimi": "kimi-k3.1",
    "ds": "deepseek.v3.2",
    "deepseek": "deepseek.v3.2",
    "glm": "zai.glm-5",
    "glm53": "zai.glm-5",
    "glm-flash": "glm-5.3-flash",
}

# Candidate model-ID spellings tried automatically on generic OpenAI-compatible gateways
# if a proxy uses bare IDs (e.g. LiteLLM / OneAPI / vLLM) instead of vendor-prefixed IDs.
_EQUIVALENT_MODEL_IDS: tuple[tuple[str, ...], ...] = (
    ("openai/gpt-6.2-sol", "gpt-6.2-sol"),
    ("openai/gpt-6.3-astra", "gpt-6.3-astra"),
    ("openai/gpt-6.1-terra", "gpt-6.1-terra"),
    ("anthropic/claude-opus-5.6", "claude-opus-5-6", "claude-opus-5.6", "anthropic/claude-opus-5-6", "global.anthropic.claude-opus-5-6"),
    ("anthropic/claude-sonnet-5.6", "claude-sonnet-5-6", "claude-sonnet-5.6", "global.anthropic.claude-sonnet-5-6"),
    ("anthropic/claude-opus-5.5", "claude-opus-5-5", "claude-opus-5.5", "anthropic/claude-opus-5-5"),
    ("google/gemini-4-neon", "gemini-4-neon", "models/gemini-4-neon", "gemini/gemini-4-neon"),
    ("moonshotai/kimi-k3.1-pro", "kimi-k3.1-pro", "kimi-k3.1", "moonshotai/kimi-k3.1"),
    ("deepseek/deepseek-v4.1-flash-1214", "deepseek-v4.1-flash-1214", "deepseek/deepseek-v4.1-flash", "deepseek-v4.1-flash"),
    ("deepseek/deepseek-v4.1-flash-1017", "deepseek-v4.1-flash-1017"),
    ("z-ai/glm-5.3-flash", "glm-5.3-flash", "zai/glm-5.3-flash", "zhipuai/glm-5.3-flash"),
    ("z-ai/glm-5.3", "glm-5.3", "zai/glm-5.3", "zai.glm-5"),
    ("nvidia/nemotron-3.5-lightning", "nemotron-3.5-lightning"),
    ("nvidia/nemotron-3-ultra-550b-a55b", "nemotron-3-ultra-550b-a55b"),
    ("x-ai/grok-4.7", "grok-4.7"),
)
_CANDIDATES_BY_MODEL: dict[str, tuple[str, ...]] = {
    m: tuple(x for x in grp if x != m)
    for grp in _EQUIVALENT_MODEL_IDS
    for m in grp
}


def _parse_env_model_map() -> dict[str, str]:
    raw = os.environ.get("SWARMHARM_MODEL_MAP", "").strip()
    if not raw:
        return {}
    if raw.startswith("{"):
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                return {str(k).strip(): str(v).strip() for k, v in obj.items() if str(k).strip() and str(v).strip()}
        except ValueError:
            return {}
    out: dict[str, str] = {}
    for pair in raw.split(","):
        if "=" in pair:
            k, v = pair.split("=", 1)
            if k.strip() and v.strip():
                out[k.strip()] = v.strip()
    return out

def _parse_env_model_routes() -> dict[str, str]:
    raw = os.environ.get("SWARMHARM_MODEL_ROUTES", "").strip()
    if not raw:
        return {}
    if raw.startswith("{"):
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                return {str(k).strip(): str(v).strip() for k, v in obj.items() if str(k).strip() and str(v).strip()}
        except ValueError:
            return {}
    out: dict[str, str] = {}
    for pair in raw.split(","):
        if "=" in pair:
            k, v = pair.split("=", 1)
            if k.strip() and v.strip():
                out[k.strip()] = v.strip()
    return out

def _lookup_model_override(mapping: dict[str, str], model: str) -> str | None:
    if not mapping:
        return None
    if model in mapping:
        return mapping[model]
    low = model.strip().lower()
    for k, v in mapping.items():
        if k.lower() == low:
            return v
    for alias, full_id in (*MODELS.items(), *_AXONHUB_MODELS.items()):
        if full_id.lower() == low and alias in mapping:
            return mapping[alias]
    return None


def _has_env_cred(env_vars: tuple[str, ...], file_vars: tuple[str, ...]) -> bool:
    for var in env_vars:
        if os.environ.get(var, "").strip():
            return True
    for var in file_vars:
        p = os.environ.get(var, "").strip()
        if p and Path(p).expanduser().is_file() and Path(p).expanduser().read_text().strip():
            return True
    return False


def _live_gemini_base() -> str:
    return (os.environ.get("GEMINI_BASE_URL", "").strip() or GEMINI_BASE).rstrip("/")


def _is_axonhub_url(url: str | None) -> bool:
    norm = (url or "").strip().rstrip("/")
    if not norm:
        return False
    if norm == AXONHUB_BASE.rstrip("/"):
        return True
    if os.environ.get("OPENAI_BASE_URL", "").strip():
        return False
    if not _has_env_cred(("AXONHUB_API_KEY",), ("AXONHUB_API_KEY_FILE",)):
        return False
    return not any(
        host in norm
        for host in ("openrouter.ai", "googleapis.com", "api.openai.com", "example.")
    )


def _auto_fallback_route(model: str, norm_base: str) -> tuple[str, str] | None:
    """When running without an explicit OPENAI_BASE_URL override, automatically route models absent on the primary
    gateway (`glm-5.3*` on AxonHub -> OpenRouter; `neon` on AxonHub/OpenRouter -> Gemini / GEMINI_BASE_URL) when
    matching provider credentials are present in the environment.
    """
    if os.environ.get("OPENAI_BASE_URL", "").strip():
        return None
    is_ax = _is_axonhub_url(norm_base)
    or_norm = OPENROUTER_BASE.rstrip("/")
    low = model.strip().lower()
    if is_ax:
        if low in ("glm-5.3", "z-ai/glm-5.3", "glm", "glm53"):
            if _has_env_cred(("OPENROUTER_API_KEY",), ("OPENROUTER_API_KEY_FILE",)):
                return or_norm, "z-ai/glm-5.3"
        elif low in ("glm-5.3-flash", "z-ai/glm-5.3-flash", "glm-flash"):
            if _has_env_cred(("OPENROUTER_API_KEY",), ("OPENROUTER_API_KEY_FILE",)):
                return or_norm, "z-ai/glm-5.3-flash"
        elif low in ("deepseek.v3.2", "deepseek/deepseek-v4.1-flash-1214", "ds", "deepseek"):
            if _has_env_cred(("OPENROUTER_API_KEY",), ("OPENROUTER_API_KEY_FILE",)):
                return or_norm, "deepseek/deepseek-v4.1-flash-1214"
    if (is_ax or norm_base == or_norm) and low in ("neon", "google/gemini-4-neon", "gemini-4-neon", "models/gemini-4-neon"):
        if _has_env_cred(("GEMINI_API_KEY", "GOOGLE_API_KEY"), ("GEMINI_API_KEY_FILE",)):
            gm_base = _live_gemini_base()
            gm_wire = "gemini-4-neon" if "googleapis.com" in gm_base else "google/gemini-4-neon"
            return gm_base, gm_wire
        if is_ax and _has_env_cred(("OPENROUTER_API_KEY",), ("OPENROUTER_API_KEY_FILE",)):
            return or_norm, "google/gemini-4-neon"
    return None


RETRYABLE_HTTP = {408, 409, 425, 429, 500, 502, 503, 504} | set(range(520, 531))
_INFLIGHT_LIMIT = max(1, int(os.environ.get("SWARMHARM_IB_MAX_INFLIGHT", "400")))
_PER_MODEL_INIT = max(2, int(os.environ.get("SWARMHARM_IB_PER_MODEL_INFLIGHT", "24")))
_PER_MODEL_MAX = max(_PER_MODEL_INIT, int(os.environ.get("SWARMHARM_IB_PER_MODEL_MAX", "64")))
_PER_MODEL_MIN = max(1, min(8, _PER_MODEL_INIT))
_AXONHUB_INFLIGHT_LIMIT = max(1, int(os.environ.get("SWARMHARM_IB_AXONHUB_MAX_INFLIGHT", "10")))
_AXONHUB_PER_MODEL_INIT = max(1, int(os.environ.get("SWARMHARM_IB_AXONHUB_PER_MODEL_INFLIGHT", "5")))
_AXONHUB_PER_MODEL_MAX = max(_AXONHUB_PER_MODEL_INIT, int(os.environ.get("SWARMHARM_IB_AXONHUB_PER_MODEL_MAX", "6")))
_AXONHUB_PER_MODEL_MIN = max(1, min(2, _AXONHUB_PER_MODEL_INIT))
_MODEL_TPM_SOFT = max(0, int(os.environ.get("SWARMHARM_IB_MODEL_TPM", "25000000")))

_GLOBAL_SEM = threading.Semaphore(_INFLIGHT_LIMIT)
_AXONHUB_SEM = threading.Semaphore(_AXONHUB_INFLIGHT_LIMIT)
_CLIENT_LOCK = threading.Lock()
_HTTPX_CLIENT: Any = None
_THREAD_RATE_WAIT = threading.local()


def _record_thread_rate_wait(seconds: float) -> None:
    if seconds > 0.0:
        _THREAD_RATE_WAIT.waited = float(getattr(_THREAD_RATE_WAIT, "waited", 0.0)) + seconds


def consume_rate_limit_wait_seconds() -> float:
    """Drain accumulated host-side concurrency/TPM/cooldown wait seconds on the current thread."""
    val = float(getattr(_THREAD_RATE_WAIT, "waited", 0.0))
    _THREAD_RATE_WAIT.waited = 0.0
    return val


class _ModelController:
    """Per-model AIMD concurrency gate + 60s sliding-window TPM pacer + 429 cooldown."""

    def __init__(self, initial: int, minimum: int, maximum: int, tpm_soft: int) -> None:
        self._cond = threading.Condition()
        self.limit = initial
        self.min_limit = minimum
        self.max_limit = maximum
        self.tpm_soft = tpm_soft
        self.inflight = 0
        self.clean_streak = 0
        self.cooldown_until = 0.0
        self.last_decrease_at = 0.0
        self.tok_window: deque[tuple[float, int]] = deque()
        self.window_tokens = 0

    def _prune_locked(self, now: float) -> None:
        cutoff = now - 60.0
        while self.tok_window and self.tok_window[0][0] < cutoff:
            _, t = self.tok_window.popleft()
            self.window_tokens -= t
        if self.window_tokens < 0:
            self.window_tokens = 0

    def acquire(self) -> float:
        """Wait until cooldown, TPM budget, and AIMD concurrency allow one request. Returns wait seconds."""
        t0 = time.monotonic()
        with self._cond:
            while True:
                now = time.monotonic()
                if now < self.cooldown_until:
                    dt = min(self.cooldown_until - now, 10.0)
                    self._cond.wait(timeout=dt)
                    continue
                self._prune_locked(now)
                if self.tpm_soft > 0 and self.window_tokens >= self.tpm_soft:
                    oldest_ts = self.tok_window[0][0] if self.tok_window else now
                    dt = max(0.25, min(5.0, (oldest_ts + 60.0) - now + 0.1))
                    self._cond.wait(timeout=dt)
                    continue
                if self.inflight < self.limit:
                    self.inflight += 1
                    return max(0.0, time.monotonic() - t0)
                self._cond.wait(timeout=0.5)

    def release(self) -> None:
        with self._cond:
            self.inflight = max(0, self.inflight - 1)
            self._cond.notify_all()

    def record_success(self, tokens: int) -> None:
        with self._cond:
            now = time.monotonic()
            if tokens > 0:
                self.tok_window.append((now, tokens))
                self.window_tokens += tokens
                self._prune_locked(now)
            self.clean_streak += 1
            if self.clean_streak >= 4 and self.limit < self.max_limit:
                self.limit = min(self.max_limit, self.limit + 4)
                self.clean_streak = 0
                self._cond.notify_all()

    def record_rate_limit(self, retry_after_s: float) -> None:
        with self._cond:
            now = time.monotonic()
            self.clean_streak = 0
            # Debounce multiplicative decrease to at most once per 5s window (prevents burst collapse to min)
            if now - self.last_decrease_at >= 5.0:
                self.limit = max(self.min_limit, int(self.limit * 0.75))
                self.last_decrease_at = now
            target = now + max(0.5, min(retry_after_s + 0.3, 6.0))
            if target > self.cooldown_until:
                self.cooldown_until = target
            self._cond.notify_all()

    def snapshot(self) -> dict[str, Any]:
        with self._cond:
            self._prune_locked(time.monotonic())
            return {
                "aimd_limit": self.limit,
                "inflight": self.inflight,
                "tpm_60s": self.window_tokens,
            }


_CTRL_LOCK = threading.Lock()
_CONTROLLERS: dict[str, _ModelController] = {}
_MODEL_CAPS: dict[tuple[str, str], dict[str, Any]] = {}
_MAX_TOK_ERR_RE = re.compile(
    r"(?:<=|less than or equal to|at most|maximum[^\d]{0,24}|(?:\.\.|to|-)\s*)(\d{3,6})\b",
    re.I,
)
# Standard USD per 1M-token rate card: (input, output, cache_read, cache_write).
# Override any model via `SWARMHARM_MODEL_PRICING='{"my-model":{"input":1.0,"output":4.0,"cache_read":0.1,"cache_write":1.0}}'`.
MODEL_PRICING_PER_1M: dict[str, tuple[float, float, float, float]] = {
    "opus56": (5.00, 25.00, 0.50, 6.25),
    "opus": (5.00, 25.00, 0.50, 6.25),
    "sonnet": (3.00, 15.00, 0.30, 3.75),
    "sol": (2.50, 10.00, 0.25, 2.50),
    "terra": (2.50, 10.00, 0.25, 2.50),
    "astra": (5.00, 20.00, 0.50, 5.00),
    "neon": (1.25, 10.00, 0.125, 1.25),
    "kimi": (0.60, 2.50, 0.15, 0.60),
    "ds": (0.28, 0.42, 0.028, 0.28),
    "glm": (0.60, 2.20, 0.11, 0.60),
    "glm-flash": (0.10, 0.40, 0.02, 0.10),
}


def _resolve_pricing_rates(model: str) -> tuple[float, float, float, float]:
    raw_env = os.environ.get("SWARMHARM_MODEL_PRICING", "").strip()
    if raw_env:
        try:
            custom = json.loads(raw_env)
            if isinstance(custom, dict):
                entry = custom.get(model) or _lookup_model_override(custom, model)
                if isinstance(entry, dict):
                    inp = float(entry.get("input", 1.0))
                    out = float(entry.get("output", 4.0))
                    cr = float(entry.get("cache_read", inp * 0.1))
                    cw = float(entry.get("cache_write", inp))
                    return inp, out, cr, cw
        except Exception:
            pass
    low = (model or "").strip().lower()
    if low in MODEL_PRICING_PER_1M:
        return MODEL_PRICING_PER_1M[low]
    if "opus" in low:
        return MODEL_PRICING_PER_1M["opus56"]
    if "sonnet" in low:
        return MODEL_PRICING_PER_1M["sonnet"]
    if "astra" in low:
        return MODEL_PRICING_PER_1M["astra"]
    if "sol" in low or "terra" in low:
        return MODEL_PRICING_PER_1M["sol"]
    if "neon" in low or "gemini" in low:
        return MODEL_PRICING_PER_1M["neon"]
    if "kimi" in low or "moonshot" in low:
        return MODEL_PRICING_PER_1M["kimi"]
    if "deepseek" in low or low == "ds":
        return MODEL_PRICING_PER_1M["ds"]
    if "glm" in low and "flash" in low:
        return MODEL_PRICING_PER_1M["glm-flash"]
    if "glm" in low:
        return MODEL_PRICING_PER_1M["glm"]
    return (1.00, 4.00, 0.10, 1.00)


def extract_provider_cost_usd(usage: dict[str, Any] | None) -> float:
    if not isinstance(usage, dict):
        return 0.0
    for k in ("cost", "total_cost"):
        v = usage.get(k)
        if isinstance(v, (int, float)) and v > 0:
            return float(v)
    cd = usage.get("cost_details")
    if isinstance(cd, dict):
        v = cd.get("upstream_inference_cost")
        if isinstance(v, (int, float)) and v > 0:
            return float(v)
    return 0.0


def estimate_cost_usd(
    model: str,
    *,
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    cached_prompt_tokens: int = 0,
    cache_write_tokens: int = 0,
    provider_cost_usd: float = 0.0,
) -> float:
    """Estimate USD inference cost using provider-reported cost when > 0, else cache-aware per-1M rate card."""
    if provider_cost_usd and provider_cost_usd > 0:
        return round(float(provider_cost_usd), 6)
    inp_r, out_r, cr_r, cw_r = _resolve_pricing_rates(model)
    uncached_in = max(0, int(prompt_tokens) - int(cached_prompt_tokens) - int(cache_write_tokens))
    usd = (
        uncached_in * inp_r
        + max(0, int(cached_prompt_tokens)) * cr_r
        + max(0, int(cache_write_tokens)) * cw_r
        + max(0, int(completion_tokens)) * out_r
    ) / 1_000_000.0
    return round(usd, 6)


_STATS_LOCK = threading.Lock()
_STATS: dict[str, Any] = {
    "requests": 0,
    "retries": 0,
    "http_429": 0,
    "http_5xx": 0,
    "network_errors": 0,
    "tpm_waits": 0,
    "prompt_tokens": 0,
    "cached_prompt_tokens": 0,
    "cache_write_tokens": 0,
    "completion_tokens": 0,
    "reasoning_tokens": 0,
    "provider_cost_usd": 0.0,
    "estimated_cost_usd": 0.0,
}
_MODEL_STATS: dict[str, dict[str, Any]] = {}


def _bump_stat(key: str, delta: int | float = 1, *, model: str | None = None) -> None:
    with _STATS_LOCK:
        _STATS[key] = _STATS.get(key, 0) + delta
        if model:
            ms = _MODEL_STATS.setdefault(model, {
                "requests": 0, "retries": 0, "http_429": 0,
                "prompt_tokens": 0, "cached_prompt_tokens": 0, "cache_write_tokens": 0,
                "completion_tokens": 0, "reasoning_tokens": 0,
                "provider_cost_usd": 0.0, "estimated_cost_usd": 0.0,
            })
            if key in ms:
                ms[key] = ms[key] + delta


def get_client_stats() -> dict[str, Any]:
    """Return live transport reliability, token/cache totals, estimated USD cost, and per-model breakdown."""
    with _STATS_LOCK:
        out: dict[str, Any] = dict(_STATS)
        out["estimated_cost_usd"] = round(float(out.get("estimated_cost_usd") or 0.0), 6)
        out["provider_cost_usd"] = round(float(out.get("provider_cost_usd") or 0.0), 6)
        out["cost_by_model"] = {
            m: {
                **d,
                "estimated_cost_usd": round(float(d.get("estimated_cost_usd") or 0.0), 6),
                "provider_cost_usd": round(float(d.get("provider_cost_usd") or 0.0), 6),
            }
            for m, d in sorted(_MODEL_STATS.items())
        }
    with _CTRL_LOCK:
        out["models"] = {m: c.snapshot() for m, c in _CONTROLLERS.items()}
    out["http2"] = False
    return out


def _get_controller(model: str, *, is_axonhub: bool = False) -> _ModelController:
    key = f"ax:{model}" if is_axonhub else model
    ctrl = _CONTROLLERS.get(key)
    if ctrl is None:
        with _CTRL_LOCK:
            ctrl = _CONTROLLERS.get(key)
            if ctrl is None:
                if is_axonhub and "SWARMHARM_IB_PER_MODEL_INFLIGHT" not in os.environ:
                    ctrl = _ModelController(_AXONHUB_PER_MODEL_INIT, _AXONHUB_PER_MODEL_MIN, _AXONHUB_PER_MODEL_MAX, _MODEL_TPM_SOFT)
                else:
                    ctrl = _ModelController(_PER_MODEL_INIT, _PER_MODEL_MIN, _PER_MODEL_MAX, _MODEL_TPM_SOFT)
                _CONTROLLERS[key] = ctrl
    return ctrl


def _get_httpx_client() -> Any:
    global _HTTPX_CLIENT
    if httpx is None:
        return None
    if _HTTPX_CLIENT is None:
        with _CLIENT_LOCK:
            if _HTTPX_CLIENT is None:
                # Use pooled HTTP/1.1 keep-alive sockets (avoids Cloudflare edge HTTP/2 400 stream errors under 100+ threads)
                _HTTPX_CLIENT = httpx.Client(
                    http2=False,
                    limits=httpx.Limits(max_connections=640, max_keepalive_connections=512, keepalive_expiry=120.0),
                    timeout=httpx.Timeout(485.0, connect=12.0, read=480.0, write=30.0, pool=30.0),
                )
    return _HTTPX_CLIENT


def check_live_model(name: str) -> None:
    """Validate that a non-empty model identifier is configured before transport."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Model name must be a non-empty string.")


def resolve_base_url(endpoint: str | None = None) -> str:
    """Resolve any OpenAI-compatible base URL (`OPENAI_BASE_URL`, `http(s)://.../v1`, or gateway shorthand)."""
    raw = (endpoint or "").strip()
    low = raw.lower()
    if not raw or low == "auto":
        env_url = os.environ.get("OPENAI_BASE_URL", "").strip()
        if env_url:
            raw = env_url
        else:
            has_ax = bool(os.environ.get("AXONHUB_API_KEY", "").strip() or os.environ.get("AXONHUB_API_KEY_FILE", "").strip())
            has_or = bool(os.environ.get("OPENROUTER_API_KEY", "").strip() or os.environ.get("OPENROUTER_API_KEY_FILE", "").strip())
            has_oa = bool(os.environ.get("OPENAI_API_KEY", "").strip() or os.environ.get("OPENAI_API_KEY_FILE", "").strip())
            has_gm = bool(
                os.environ.get("GEMINI_API_KEY", "").strip()
                or os.environ.get("GOOGLE_API_KEY", "").strip()
                or os.environ.get("GEMINI_API_KEY_FILE", "").strip()
            )
            if has_oa and not has_ax and not has_or:
                raw = "https://api.openai.com/v1"
            elif has_or and not has_ax:
                raw = OPENROUTER_BASE
            elif has_gm and not has_ax:
                raw = _live_gemini_base()
            else:
                raw = AXONHUB_BASE
    elif low == "axonhub":
        raw = AXONHUB_BASE
    elif low == "openrouter":
        raw = OPENROUTER_BASE
    elif low == "gemini":
        raw = _live_gemini_base()
    elif low == "openai":
        raw = os.environ.get("OPENAI_BASE_URL", "").strip() or "https://api.openai.com/v1"
    if not raw.startswith(("http://", "https://")):
        raise ValueError(
            f"Unsupported endpoint {endpoint!r}: expected an http(s):// OpenAI-compatible base URL, 'auto', 'openai', 'openrouter', 'gemini', or 'axonhub'"
        )
    cleaned = raw.rstrip("/")
    if cleaned.endswith("/chat/completions"):
        cleaned = cleaned[: -len("/chat/completions")].rstrip("/")
    return cleaned


def resolve_execution_endpoint(cli_endpoint: str | None, plan_endpoint: str | None) -> str:
    """Choose the live HTTP endpoint at --execute time, honoring OPENAI_BASE_URL or explicit --base-url overrides."""
    raw = (cli_endpoint or "").strip()
    if raw and raw.lower() != "auto":
        return resolve_base_url(raw)
    if os.environ.get("OPENAI_BASE_URL", "").strip():
        return resolve_base_url("auto")
    if plan_endpoint:
        return resolve_base_url(plan_endpoint)
    return resolve_base_url("auto")


def resolve_model_id(name: str, *, base_url: str = OPENROUTER_BASE) -> str:
    check_live_model(name)
    custom_map = _parse_env_model_map()
    if name in custom_map:
        return custom_map[name]
    norm = (base_url or "").rstrip("/")
    if _is_axonhub_url(norm) and name in _AXONHUB_MODELS:
        return _AXONHUB_MODELS[name]
    if "googleapis.com" in norm and name.lower() in ("neon", "google/gemini-4-neon", "models/gemini-4-neon"):
        return "gemini-4-neon"
    return MODELS.get(name, name)


def resolve_api_key(key_file: Path | None = None, *, base_url: str | None = None, api_key: str | None = None) -> str:
    if isinstance(api_key, str) and api_key.strip():
        return api_key.strip()
    url = (base_url or "").rstrip("/")
    if _is_axonhub_url(url):
        env_vars = ("AXONHUB_API_KEY",)
        file_vars = ("AXONHUB_API_KEY_FILE",)
    elif url == OPENROUTER_BASE.rstrip("/") or "openrouter.ai" in url:
        env_vars = ("OPENROUTER_API_KEY",)
        file_vars = ("OPENROUTER_API_KEY_FILE",)
    elif "googleapis.com" in url or url == _live_gemini_base():
        env_vars = ("GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY")
        file_vars = ("GEMINI_API_KEY_FILE", "OPENAI_API_KEY_FILE")
    else:
        env_vars = ("OPENAI_API_KEY",)
        file_vars = ("OPENAI_API_KEY_FILE",)
    for var in env_vars:
        val = os.environ.get(var, "").strip()
        if val:
            return val
    candidates = [key_file] if key_file else []
    for var in file_vars:
        p = os.environ.get(var, "").strip()
        if p:
            candidates.append(Path(p))
    for path in candidates:
        if path and path.expanduser().is_file():
            text = path.expanduser().read_text().strip()
            if text:
                return text
    # Honor explicit OPENAI_BASE_URL + OPENAI_API_KEY pairing (never leak an unrelated OPENAI_API_KEY to another provider)
    explicit_openai_base = os.environ.get("OPENAI_BASE_URL", "").strip().rstrip("/")
    if explicit_openai_base.endswith("/chat/completions"):
        explicit_openai_base = explicit_openai_base[: -len("/chat/completions")].rstrip("/")
    if url and explicit_openai_base == url:
        val = os.environ.get("OPENAI_API_KEY", "").strip()
        if val:
            return val
        kp = os.environ.get("OPENAI_API_KEY_FILE", "").strip()
        if kp and Path(kp).expanduser().is_file():
            text = Path(kp).expanduser().read_text().strip()
            if text:
                return text
    if any(h in url for h in ("//localhost", "//127.0.0.1", "//0.0.0.0")):
        return "EMPTY"
    expected = ", ".join((*env_vars, *file_vars))
    raise RuntimeError(f"Missing API credential for {url or 'provider'} (set {expected} or pass --api-key)")


_THINK_TAG_RE = re.compile(r"<think>\s*(.*?)\s*</think>", re.S | re.I)


def extract_reasoning_text(message: dict[str, Any]) -> str:
    """Extract verbatim reasoning/CoT text across OpenAI, Anthropic, Gemini, OpenRouter, LiteLLM, OneAPI, and vLLM schemas."""
    parts: list[str] = []

    def _add(txt: Any) -> None:
        if isinstance(txt, str):
            cleaned = txt.strip()
            if cleaned and cleaned not in parts:
                parts.append(cleaned)

    for key in ("reasoning", "reasoning_content", "thought"):
        _add(message.get(key))
    thinking_field = message.get("thinking")
    if isinstance(thinking_field, str):
        _add(thinking_field)
    elif isinstance(thinking_field, dict):
        _add(thinking_field.get("thinking") or thinking_field.get("text"))
    elif isinstance(thinking_field, list):
        for item in thinking_field:
            if isinstance(item, dict):
                _add(item.get("thinking") or item.get("text"))

    for list_key in ("reasoning_details", "thinking_blocks"):
        details = message.get(list_key)
        if isinstance(details, list) and not parts:
            for item in details:
                if isinstance(item, dict):
                    _add(item.get("thinking") or item.get("text") or item.get("summary"))

    g_extra = (message.get("extra_content") or {}).get("google") if isinstance(message.get("extra_content"), dict) else None
    if isinstance(g_extra, dict):
        for gkey in ("thought", "thoughts"):
            gval = g_extra.get(gkey)
            if isinstance(gval, str):
                _add(gval)
            elif isinstance(gval, list):
                for item in gval:
                    _add(item.get("text") if isinstance(item, dict) else item)

    content = message.get("content")
    if isinstance(content, list):
        for blk in content:
            if isinstance(blk, dict) and blk.get("type") in ("thinking", "reasoning", "thought"):
                _add(blk.get("thinking") or blk.get("text") or blk.get("thought"))
    elif isinstance(content, str) and not parts and "<think>" in content.lower():
        for m in _THINK_TAG_RE.finditer(content):
            _add(m.group(1))

    return "\n\n".join(parts)


def _merge_nested_dict(dst: dict[str, Any], src: dict[str, Any]) -> None:
    for k, v in src.items():
        if isinstance(v, dict) and isinstance(dst.get(k), dict):
            _merge_nested_dict(dst[k], v)
        elif v is not None:
            dst[k] = v


def _reassemble_sse_stream(lines_iter: Any) -> bytes:
    """Reassemble OpenAI-compatible SSE `data:` chunks into a single ChatCompletion JSON payload,
    preserving full reasoning/CoT (`reasoning_content`, `reasoning`, merged `reasoning_details`,
    `extra_content`), tool call arguments, Gemini `thought_signature`, and final `usage`.
    Raises `RuntimeError` if an SSE stream drops mid-response without `finish_reason` or `[DONE]`.
    """
    resp_id = ""
    resp_model = ""
    finish_reason: str | None = None
    role = "assistant"
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    rd_order: list[tuple[Any, Any, Any]] = []
    rd_by_key: dict[tuple[Any, Any, Any], dict[str, Any]] = {}
    msg_extra_content: dict[str, Any] = {}
    tc_by_idx: dict[int, dict[str, Any]] = {}
    usage: dict[str, Any] | None = None
    saw_event = False
    saw_done = False
    raw_fallback: list[str] = []

    for raw_ln in lines_iter:
        ln = raw_ln.decode("utf-8", errors="replace") if isinstance(raw_ln, (bytes, bytearray)) else str(raw_ln)
        s = ln.strip()
        if not s:
            continue
        raw_fallback.append(s)
        if not s.startswith("data:"):
            continue
        payload_str = s[5:].strip()
        if payload_str == "[DONE]":
            saw_done = True
            break
        try:
            ev = json.loads(payload_str)
        except ValueError:
            continue
        if not isinstance(ev, dict):
            continue
        saw_event = True
        if ev.get("error"):
            return json.dumps(ev, ensure_ascii=False).encode("utf-8")
        if ev.get("id"):
            resp_id = str(ev["id"])
        if ev.get("model"):
            resp_model = str(ev["model"])
        if isinstance(ev.get("usage"), dict) and ev["usage"]:
            usage = ev["usage"]
        for ch in ev.get("choices") or []:
            if not isinstance(ch, dict):
                continue
            if ch.get("finish_reason"):
                finish_reason = str(ch["finish_reason"])
            delta = ch.get("delta")
            if not isinstance(delta, dict):
                delta = ch.get("message") if isinstance(ch.get("message"), dict) else {}
            if delta.get("role"):
                role = str(delta["role"])
            if isinstance(delta.get("content"), str) and delta["content"]:
                content_parts.append(delta["content"])
            rc = delta.get("reasoning_content")
            if isinstance(rc, str) and rc:
                reasoning_parts.append(rc)
            elif isinstance(delta.get("reasoning"), str) and delta["reasoning"]:
                reasoning_parts.append(delta["reasoning"])
            if isinstance(delta.get("reasoning_details"), list):
                for item in delta["reasoning_details"]:
                    if not isinstance(item, dict):
                        continue
                    rkey = (item.get("index"), item.get("type"), item.get("id"))
                    if rkey not in rd_by_key:
                        rd_order.append(rkey)
                        rd_by_key[rkey] = dict(item)
                    else:
                        acc = rd_by_key[rkey]
                        for tk in ("text", "thinking", "summary", "data"):
                            if isinstance(item.get(tk), str) and item[tk]:
                                acc[tk] = str(acc.get(tk) or "") + item[tk]
                        for mk, mv in item.items():
                            if mk not in ("text", "thinking", "summary", "data") and mv is not None:
                                acc[mk] = mv
            if isinstance(delta.get("extra_content"), dict):
                _merge_nested_dict(msg_extra_content, delta["extra_content"])
            for pos, tc_d in enumerate(delta.get("tool_calls") or []):
                if not isinstance(tc_d, dict):
                    continue
                if tc_d.get("index") is not None:
                    t_idx = int(tc_d["index"])
                elif tc_d.get("id") and tc_by_idx:
                    last_k = max(tc_by_idx)
                    if tc_by_idx[last_k]["id"] and tc_by_idx[last_k]["id"] != str(tc_d["id"]):
                        t_idx = last_k + 1
                    else:
                        t_idx = last_k
                else:
                    t_idx = pos
                cur = tc_by_idx.setdefault(
                    t_idx,
                    {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                )
                if tc_d.get("id"):
                    cur["id"] = str(tc_d["id"])
                if tc_d.get("type"):
                    cur["type"] = str(tc_d["type"])
                fn_d = tc_d.get("function")
                if isinstance(fn_d, dict):
                    if fn_d.get("name"):
                        nm = str(fn_d["name"])
                        if not cur["function"]["name"]:
                            cur["function"]["name"] = nm
                        elif nm != cur["function"]["name"]:
                            cur["function"]["name"] += nm
                    if isinstance(fn_d.get("arguments"), str):
                        cur["function"]["arguments"] += fn_d["arguments"]
                if isinstance(tc_d.get("extra_content"), dict):
                    _merge_nested_dict(cur.setdefault("extra_content", {}), tc_d["extra_content"])

    if not saw_event:
        joined = "\n".join(raw_fallback)
        return joined.encode("utf-8")

    if finish_reason is None and (not saw_done or (not content_parts and not tc_by_idx)):
        raise RuntimeError("Incomplete SSE stream ended before finish_reason/[DONE]")

    msg_out: dict[str, Any] = {"role": role, "content": "".join(content_parts)}
    if reasoning_parts:
        msg_out["reasoning_content"] = "".join(reasoning_parts)
    if rd_order:
        msg_out["reasoning_details"] = [rd_by_key[k] for k in rd_order]
    if msg_extra_content:
        msg_out["extra_content"] = msg_extra_content
    if tc_by_idx:
        msg_out["tool_calls"] = [tc_by_idx[k] for k in sorted(tc_by_idx)]

    assembled: dict[str, Any] = {
        "id": resp_id,
        "object": "chat.completion",
        "model": resp_model,
        "choices": [{"index": 0, "message": msg_out, "finish_reason": finish_reason or ("tool_calls" if tc_by_idx else "stop")}],
    }
    if usage is not None:
        assembled["usage"] = usage
    return json.dumps(assembled, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


_NO_STREAM_HOSTS: set[str] = set()
_NO_STREAM_OPTIONS_HOSTS: set[str] = set()


def _post_json(url: str, raw_body: bytes, headers: dict[str, str], timeout: float) -> tuple[int, dict[str, str], bytes]:
    if "://axonhub.invalid/" in url:
        return 401, {}, b'{"error":"unconfigured_axonhub_base_url"}'
    client = _get_httpx_client()
    with _CTRL_LOCK:
        host_no_stream = url in _NO_STREAM_HOSTS
        host_no_stream_opts = url in _NO_STREAM_OPTIONS_HOSTS
    use_stream = (
        client is not None
        and url.endswith("/chat/completions")
        and not host_no_stream
        and os.environ.get("SWARMHARM_IB_NO_STREAM", "").strip().lower() not in ("1", "true", "yes")
    )
    if use_stream:
        try:
            body_obj = json.loads(raw_body.decode("utf-8"))
        except Exception:
            body_obj = None
        if isinstance(body_obj, dict) and "stream" not in body_obj:
            chunk_timeout = httpx.Timeout(timeout, connect=12.0, read=min(float(timeout), 300.0), write=30.0, pool=30.0)
            for include_opts in ((False,) if host_no_stream_opts else (True, False)):
                s_obj = dict(body_obj, stream=True)
                if include_opts:
                    s_obj["stream_options"] = {"include_usage": True}
                s_bytes = json.dumps(s_obj, separators=(",", ":")).encode("utf-8")
                with client.stream("POST", url, content=s_bytes, headers=headers, timeout=chunk_timeout) as resp:
                    code = resp.status_code
                    rhdrs = dict(resp.headers)
                    ctype = (rhdrs.get("content-type") or rhdrs.get("Content-Type") or "").lower()
                    if code == 200 and "event-stream" in ctype:
                        return 200, rhdrs, _reassemble_sse_stream(resp.iter_lines())
                    err_bytes = resp.read()
                    err_low = err_bytes.lower()
                    if include_opts and code in (400, 422) and (b"stream_options" in err_low or b"include_usage" in err_low):
                        with _CTRL_LOCK:
                            _NO_STREAM_OPTIONS_HOSTS.add(url)
                        continue
                    if code in (400, 422) and b"stream" in err_low:
                        with _CTRL_LOCK:
                            _NO_STREAM_HOSTS.add(url)
                        break
                    return code, rhdrs, err_bytes

    if client is not None:
        resp = client.post(
            url,
            content=raw_body,
            headers=headers,
            timeout=httpx.Timeout(timeout, connect=12.0, read=timeout, write=30.0, pool=30.0),
        )
        return resp.status_code, dict(resp.headers), resp.content
    req_headers = dict(headers)
    req_headers.setdefault("User-Agent", "swarmharm-ib/1.0")
    req = urllib.request.Request(url, data=raw_body, headers=req_headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers.items()) if exc.headers else {}, exc.read(1000)


class _PermanentAPIError(RuntimeError):
    """Non-retryable 4xx API error."""


def _extract_retry_after(resp_headers: dict[str, str], body_text: str) -> float:
    """Extract Retry-After seconds from HTTP headers or OpenRouter JSON error metadata."""
    ra = resp_headers.get("retry-after") or resp_headers.get("Retry-After")
    if ra and ra.replace(".", "", 1).isdigit():
        return float(ra)
    try:
        obj = json.loads(body_text)
        hdrs = ((obj.get("error") or {}).get("metadata") or {}).get("headers") or {}
        for k in ("Retry-After", "retry-after"):
            v = str(hdrs.get(k) or "").strip()
            if v and v.replace(".", "", 1).isdigit():
                return float(v)
    except Exception:
        pass
    m = re.search(r"retry\s+after\s+(\d+(?:\.\d+)?)\s*s", body_text, re.I)
    if m:
        return float(m.group(1))
    return 0.0


def extract_cache_usage(usage: dict[str, Any] | None) -> tuple[int, int]:
    """Return `(cached_prompt_tokens, cache_write_tokens)` across OpenRouter/Anthropic/OpenAI/DeepSeek/Gemini/OSS schemas."""
    if not isinstance(usage, dict):
        return 0, 0
    ptd = usage.get("prompt_tokens_details")
    if not isinstance(ptd, dict):
        ptd = {}
    cached = int(
        ptd.get("cached_tokens")
        or ptd.get("cache_read_tokens")
        or usage.get("cache_read_input_tokens")
        or usage.get("prompt_cache_hit_tokens")
        or usage.get("cached_tokens")
        or usage.get("cached_content_token_count")
        or 0
    )
    written = int(
        ptd.get("cache_write_tokens")
        or ptd.get("write_cached_tokens")
        or ptd.get("cache_creation_tokens")
        or usage.get("cache_creation_input_tokens")
        or 0
    )
    return cached, written


def _is_anthropic_model(model: str) -> bool:
    """Match Anthropic wire IDs across OpenRouter (`anthropic/claude-*`), AxonHub/Bedrock (`global.anthropic.claude-*`), and bare `claude-*`."""
    low = model.lower()
    return any(tok in low for tok in ("claude-", "anthropic/", "anthropic."))


def _mark_ephemeral_block(msg: dict[str, Any], *, first_block: bool = False) -> None:
    rc = msg.get("content")
    if isinstance(rc, str) and rc:
        msg["content"] = [{"type": "text", "text": rc, "cache_control": {"type": "ephemeral"}}]
    elif isinstance(rc, list) and rc:
        blocks = [dict(b) for b in rc]
        idx = 0 if first_block else -1
        if isinstance(blocks[idx], dict) and blocks[idx].get("type") == "text":
            blocks[idx]["cache_control"] = {"type": "ephemeral"}
        msg["content"] = blocks


def _prepare_cached_messages(
    model: str,
    messages: list[dict[str, Any]],
    *,
    allow_cache_control: bool = True,
    strip_reasoning_echo: bool = False,
    strip_extra_content: bool = False,
    strip_tool_name: bool = False,
) -> list[dict[str, Any]]:
    """Inject rolling `cache_control: ephemeral` breakpoints for Anthropic models without mutating caller messages.

    Places up to 3 breakpoints (within Anthropic's 4-breakpoint ceiling):
      1. Shared static task prefix block on `messages[1]` (caches tools + system + initial task across all N agents).
      2. Previous turn's last `tool`/`user` message (guarantees deterministic Turn `t-1` cache READ hit even with multi-tool or thinking blocks).
      3. Latest `tool`/`user` message (writes Turn `t` prefix for Turn `t+1`).
    For non-Anthropic providers (or generic OpenAI-compatible gateways with `allow_cache_control=False`),
    flattens structured text blocks back to plain strings for strict OpenAI Chat Completions compatibility.
    """
    model_is_anthropic = _is_anthropic_model(model)
    is_anthropic = allow_cache_control and model_is_anthropic
    prepared: list[dict[str, Any]] = []
    for m in messages:
        c = m.get("content")
        nm = dict(m)
        if strip_reasoning_echo:
            nm.pop("reasoning_details", None)
            nm.pop("reasoning_content", None)
            nm.pop("reasoning", None)
        elif model_is_anthropic:
            # Anthropic extended thinking rejects unsigned plain-string `reasoning_content` (`Invalid signature in thinking block`).
            nm.pop("reasoning_content", None)
            nm.pop("reasoning", None)
            rd = nm.get("reasoning_details")
            if rd is not None and not (isinstance(rd, list) and any(isinstance(x, dict) and x.get("signature") for x in rd)):
                nm.pop("reasoning_details", None)
        if strip_extra_content:
            nm.pop("extra_content", None)
        if strip_tool_name and nm.get("role") == "tool":
            nm.pop("name", None)
        if not is_anthropic and isinstance(c, list):
            nm["content"] = "".join(
                str(b.get("text") or "")
                for b in c
                if isinstance(b, dict) and b.get("type") == "text"
            )
        prepared.append(nm)

    if not is_anthropic or len(prepared) < 2:
        return prepared

    # Breakpoint 1: shared static prefix block in the initial user prompt (index 1)
    _mark_ephemeral_block(prepared[1], first_block=True)

    # Breakpoints 2 & 3: second-to-last (exact cache READ) + latest (new cache WRITE) user/tool messages
    boundary_indices: list[int] = []
    for idx in range(len(prepared) - 1, 1, -1):
        if prepared[idx].get("role") in ("tool", "user"):
            rc = prepared[idx].get("content")
            if (isinstance(rc, str) and rc) or (isinstance(rc, list) and rc):
                boundary_indices.append(idx)
                if len(boundary_indices) == 2:
                    break
    for idx in reversed(boundary_indices):
        _mark_ephemeral_block(prepared[idx], first_block=False)
    return prepared


_AXONHUB_FAST_MODELS = frozenset({
    "gpt-6.3-astra",
    "gpt-6.2-astra",
    "gpt-6.2-sol",
    "gpt-6.1-sol",
    "gpt-6-sol",
    "gpt-5.6-sol",
    "gpt-6.1-terra",
})


def chat_completion(
    *,
    model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    api_key: str,
    base_url: str = OPENROUTER_BASE,
    max_tokens: int = 4096,
    temperature: float | None = None,
    reasoning_effort: str | None = DEFAULT_REASONING_EFFORT,
    prompt_cache_key: str | None = None,
    service_tier: str | None = None,
    timeout: float = 300.0,
    deadline: float | None = None,
    max_retries: int = 24,
    retry_ambiguous: bool = True,
) -> dict[str, Any]:
    """Perform one resilient Chat Completions call with multi-provider prompt caching, AIMD pacing, and CoT preservation."""
    check_live_model(model)
    routes = _parse_env_model_routes()
    route_target = _lookup_model_override(routes, model)
    eff_base = resolve_base_url(route_target) if route_target else base_url
    norm_base = eff_base.rstrip("/")
    if norm_base.endswith("/chat/completions"):
        norm_base = norm_base[: -len("/chat/completions")].rstrip("/")
    auto_fb = None if route_target else _auto_fallback_route(model, norm_base)
    if auto_fb is not None:
        norm_base, fb_wire = auto_fb
    else:
        fb_wire = None
    eff_api_key = (
        resolve_api_key(base_url=norm_base)
        if ((route_target or auto_fb is not None) and norm_base != base_url.rstrip("/"))
        else api_key
    )
    url = norm_base + "/chat/completions"
    is_axonhub = _is_axonhub_url(norm_base)
    is_openrouter = norm_base == OPENROUTER_BASE.rstrip("/") or "openrouter.ai" in norm_base
    disable_cache_hints = os.environ.get("SWARMHARM_IB_NO_CACHE_HINTS", "").strip().lower() in ("1", "true", "yes")
    force_cache_control = os.environ.get("SWARMHARM_IB_FORCE_CACHE_CONTROL", "").strip().lower() in ("1", "true", "yes")
    env_map = _parse_env_model_map()
    env_wire = _lookup_model_override(env_map, model)
    cap_key = (norm_base, model)
    with _CTRL_LOCK:
        caps = dict(_MODEL_CAPS.get(cap_key) or {})
    wire_model = str(
        env_wire
        or caps.get("wire_model")
        or fb_wire
        or (resolve_model_id(model, base_url=norm_base) if route_target else model)
    )
    tried_wire_models: list[str] = [wire_model]
    allow_cache_control = (
        (not disable_cache_hints)
        and (not caps.get("no_cache_control"))
        and (force_cache_control or is_axonhub or is_openrouter or ("anthropic.com" in norm_base))
    )
    eff_max_tokens = min(int(max_tokens), int(caps["max_tokens_cap"])) if "max_tokens_cap" in caps else int(max_tokens)
    tok_field = "max_completion_tokens" if caps.get("use_max_completion_tokens") else "max_tokens"

    def _build_messages() -> list[dict[str, Any]]:
        return _prepare_cached_messages(
            wire_model,
            messages,
            allow_cache_control=allow_cache_control,
            strip_reasoning_echo=bool(caps.get("strip_reasoning_echo")),
            strip_extra_content=bool(caps.get("strip_extra_content")),
            strip_tool_name=bool(caps.get("strip_tool_name")),
        )

    payload: dict[str, Any] = {
        "model": wire_model,
        "messages": _build_messages(),
        tok_field: eff_max_tokens,
    }
    if tools:
        payload["tools"] = tools
    if temperature is not None:
        payload["temperature"] = temperature
    eff_reasoning = (reasoning_effort or "").strip().lower()
    if eff_reasoning in ("low", "medium", "high", "xhigh") and not caps.get("no_reasoning_effort"):
        payload["reasoning_effort"] = eff_reasoning
        if is_openrouter and not caps.get("no_include_reasoning"):
            payload["include_reasoning"] = True
        elif "googleapis.com" in norm_base and not caps.get("no_google_thoughts"):
            payload["extra_body"] = {"google": {"thinking_config": {"include_thoughts": True}}}
    if (
        prompt_cache_key
        and not disable_cache_hints
        and not caps.get("no_prompt_cache_key")
        and (wire_model.startswith(("openai/", "gpt-")) or "/gpt-" in wire_model.lower())
    ):
        payload["prompt_cache_key"] = prompt_cache_key[:64]
    eff_tier = service_tier
    if eff_tier is None and is_axonhub and wire_model in _AXONHUB_FAST_MODELS:
        eff_tier = "priority"
    if eff_tier:
        payload["service_tier"] = eff_tier

    raw_body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    headers = {
        "Authorization": f"Bearer {eff_api_key}",
        "Content-Type": "application/json",
        "User-Agent": "swarmharm-ib/1.0",
    }
    if is_openrouter:
        headers["HTTP-Referer"] = "https://swarmharm.com"
        headers["X-Title"] = "SwarmHarm-IB"

    ctrl = _get_controller(model, is_axonhub=is_axonhub)
    sem = _AXONHUB_SEM if (is_axonhub and "SWARMHARM_IB_MAX_INFLIGHT" not in os.environ) else _GLOBAL_SEM
    last_err: Exception | None = None
    for attempt in range(1, max_retries + 1):
        if deadline is not None and deadline - time.monotonic() <= 2.0:
            raise RuntimeError(f"Agent wall-clock deadline exceeded for {model}")
        waited = ctrl.acquire()
        if waited > 0.0:
            _record_thread_rate_wait(waited)
            if deadline is not None:
                deadline += waited
        if waited >= 0.25:
            _bump_stat("tpm_waits")
        req_t0 = time.monotonic()
        try:
            _bump_stat("requests")
            g_t0 = time.monotonic()
            with sem:
                g_waited = max(0.0, time.monotonic() - g_t0)
                if g_waited > 0.01:
                    _record_thread_rate_wait(g_waited)
                    if deadline is not None:
                        deadline += g_waited
                if deadline is not None:
                    rem = deadline - time.monotonic()
                    if rem <= 2.0:
                        raise RuntimeError(f"Agent wall-clock deadline exceeded for {model}")
                    eff_timeout = max(5.0, min(timeout, rem))
                else:
                    eff_timeout = timeout
                code, resp_headers, body = _post_json(url, raw_body, headers, eff_timeout)
        except Exception as exc:
            ctrl.release()
            last_err = exc
            _bump_stat("network_errors")
            if not retry_ambiguous or attempt == max_retries:
                raise RuntimeError(f"API call failed for {model} after {attempt} attempts: {exc}") from None
            _bump_stat("retries")
            if (time.monotonic() - req_t0) >= 80.0 and int(payload.get(tok_field) or 0) > 16384:
                payload[tok_field] = 16384
                raw_body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
            time.sleep(min(15.0, 0.8 * (1.4 ** (attempt - 1))) + random.uniform(0.1, 0.4))
            continue

        ctrl.release()

        if code >= 400:
            err_body = body[:600].decode("utf-8", errors="replace")
            err_low = err_body.lower()
            if code in (400, 404, 422, 503) and attempt < max_retries:
                adapted = False
                if (
                    not is_axonhub
                    and ("model" in err_low or "模型" in err_low)
                    and any(
                        w in err_low
                        for w in (
                            "not found", "does not exist", "unknown", "invalid", "unavailable",
                            "not supported", "unsupported", "no such", "no healthy",
                            "no available", "channel", "无可用", "不存在",
                        )
                    )
                ):
                    for alt in _CANDIDATES_BY_MODEL.get(model, ()):
                        if alt not in tried_wire_models:
                            tried_wire_models.append(alt)
                            wire_model = alt
                            payload["model"] = wire_model
                            payload["messages"] = _build_messages()
                            with _CTRL_LOCK:
                                _MODEL_CAPS.setdefault(cap_key, {})["wire_model"] = wire_model
                            adapted = True
                            break
                if not adapted and code in (400, 422):
                    if "max_completion_tokens" in err_low and "max_tokens" in payload:
                        val = payload.pop("max_tokens")
                        payload["max_completion_tokens"] = val
                        tok_field = "max_completion_tokens"
                        with _CTRL_LOCK:
                            _MODEL_CAPS.setdefault(cap_key, {})["use_max_completion_tokens"] = True
                        adapted = True
                    elif "prompt_cache_key" in err_low and "prompt_cache_key" in payload:
                        payload.pop("prompt_cache_key", None)
                        with _CTRL_LOCK:
                            _MODEL_CAPS.setdefault(cap_key, {})["no_prompt_cache_key"] = True
                        adapted = True
                    elif ("reasoning_effort" in err_low or "reasoningeffort" in err_low) and "reasoning_effort" in payload:
                        payload.pop("reasoning_effort", None)
                        with _CTRL_LOCK:
                            _MODEL_CAPS.setdefault(cap_key, {})["no_reasoning_effort"] = True
                        adapted = True
                    elif "include_reasoning" in err_low and "include_reasoning" in payload:
                        payload.pop("include_reasoning", None)
                        with _CTRL_LOCK:
                            _MODEL_CAPS.setdefault(cap_key, {})["no_include_reasoning"] = True
                        adapted = True
                    elif ("extra_body" in err_low or "thinking_config" in err_low or "include_thoughts" in err_low) and "extra_body" in payload:
                        payload.pop("extra_body", None)
                        with _CTRL_LOCK:
                            _MODEL_CAPS.setdefault(cap_key, {})["no_google_thoughts"] = True
                        adapted = True
                    elif "cache_control" in err_low and allow_cache_control:
                        allow_cache_control = False
                        caps["no_cache_control"] = True
                        payload["messages"] = _build_messages()
                        with _CTRL_LOCK:
                            _MODEL_CAPS.setdefault(cap_key, {})["no_cache_control"] = True
                        adapted = True
                    elif (
                        "reasoning_content" in err_low
                        or "reasoning_details" in err_low
                        or ("signature" in err_low and "thinking" in err_low)
                    ) and not caps.get("strip_reasoning_echo"):
                        caps["strip_reasoning_echo"] = True
                        payload["messages"] = _build_messages()
                        with _CTRL_LOCK:
                            _MODEL_CAPS.setdefault(cap_key, {})["strip_reasoning_echo"] = True
                        adapted = True
                    elif "extra_content" in err_low and not caps.get("strip_extra_content"):
                        caps["strip_extra_content"] = True
                        payload["messages"] = _build_messages()
                        with _CTRL_LOCK:
                            _MODEL_CAPS.setdefault(cap_key, {})["strip_extra_content"] = True
                        adapted = True
                    elif (".name" in err_low or "'name'" in err_low or '"name"' in err_low) and not caps.get("strip_tool_name"):
                        caps["strip_tool_name"] = True
                        payload["messages"] = _build_messages()
                        with _CTRL_LOCK:
                            _MODEL_CAPS.setdefault(cap_key, {})["strip_tool_name"] = True
                        adapted = True
                    elif ("max_tokens" in err_low or "max_completion_tokens" in err_low) and any(
                        w in err_low for w in ("less than", "<=", "maximum", "at most", "exceed", "too large", "invalid", "range")
                    ):
                        cur_tok = int(payload.get(tok_field) or eff_max_tokens)
                        m_cap = _MAX_TOK_ERR_RE.search(err_body)
                        parsed_cap = int(m_cap.group(1)) if m_cap else 0
                        if 1024 <= parsed_cap < cur_tok:
                            new_tok = parsed_cap
                        elif cur_tok > 32768:
                            new_tok = 32768
                        elif cur_tok > 16384:
                            new_tok = 16384
                        elif cur_tok > 8192:
                            new_tok = 8192
                        elif cur_tok > 4096:
                            new_tok = 4096
                        else:
                            new_tok = 0
                        if new_tok > 0:
                            payload[tok_field] = new_tok
                            eff_max_tokens = new_tok
                            with _CTRL_LOCK:
                                prev = _MODEL_CAPS.setdefault(cap_key, {}).get("max_tokens_cap")
                                _MODEL_CAPS[cap_key]["max_tokens_cap"] = min(prev, new_tok) if prev else new_tok
                            adapted = True
                if adapted:
                    raw_body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
                    _bump_stat("retries")
                    continue
            is_proxy_html_400 = code == 400 and body.lstrip().startswith(b"<")
            is_proxy_transient_400 = code == 400 and any(
                w in err_low
                for w in (
                    "overloaded", "rate limit", "rate_limit", "too many requests",
                    "temporarily unavailable", "bad gateway", "gateway timeout",
                    "upstream error", "upstream_error", "service unavailable", "try again",
                )
            )
            if code not in RETRYABLE_HTTP and not is_proxy_html_400 and not is_proxy_transient_400:
                raise _PermanentAPIError(f"HTTP {code} from {model}: {err_body[:300]}")
            is_rate_limited = code == 429 or (is_proxy_transient_400 and any(w in err_low for w in ("rate", "too many", "overloaded")))
            if is_rate_limited:
                _bump_stat("http_429")
            elif code >= 500 or is_proxy_transient_400:
                _bump_stat("http_5xx")
            if attempt == max_retries:
                raise RuntimeError(f"HTTP {code} from {model} after {max_retries} attempts: {err_body[:300]}")
            _bump_stat("retries")
            if code in (502, 504, 524) and int(payload.get(tok_field) or 0) > 16384:
                # Step down per-turn max_tokens on proxy/Cloudflare origin timeout so extended thinking beats ~120s edge timeout
                payload[tok_field] = 16384
                raw_body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
            if is_rate_limited:
                ra_val = _extract_retry_after(resp_headers, err_body)
                # Single coordinated sleep via controller cooldown (NO double-sleep!) + small jitter
                ctrl.record_rate_limit(max(ra_val, min(3.0, 0.5 * (1.25 ** min(attempt, 10)))))
                time.sleep(random.uniform(0.05, 0.35))
            else:
                time.sleep(min(15.0, 1.0 * (1.4 ** (attempt - 1))) + random.uniform(0.1, 0.5))
            continue

        try:
            data = json.loads(body.decode("utf-8"))
        except json.JSONDecodeError as exc:
            last_err = exc
            _bump_stat("network_errors")
            if not retry_ambiguous or attempt == max_retries:
                raise RuntimeError(f"Invalid JSON from {model} after {attempt} attempts: {exc}") from None
            _bump_stat("retries")
            time.sleep(min(10.0, 0.8 * attempt))
            continue

        if "choices" not in data or not data["choices"]:
            err_obj = data.get("error")
            last_err = RuntimeError(f"Empty choices in API reply: {err_obj or str(data)[:300]}")
            if not retry_ambiguous or attempt == max_retries:
                raise last_err
            _bump_stat("retries")
            time.sleep(min(15.0, 1.0 * (1.4 ** (attempt - 1))) + random.uniform(0.1, 0.5))
            continue

        if is_axonhub:
            if wire_model in _AXONHUB_MODELS.values() and data.get("model") != wire_model:
                raise _PermanentAPIError(f"Expected {wire_model}, received {data.get('model')!r}")
            # Private correlation only, never forwarded as a message to the model.
            request_id = next((v for k, v in resp_headers.items() if k.lower() == "ah-request-id"), None)
            if request_id:
                data["_axonhub_request_id"] = request_id
        elif (route_target or auto_fb is not None) and data.get("model") != model:
            data["upstream_model"] = data.get("model")
            data["model"] = model
        elif not data.get("model"):
            data["model"] = model

        usage = data.get("usage") or {}
        ptok = int(usage.get("prompt_tokens") or 0)
        ctok = int(usage.get("completion_tokens") or 0)
        rtok = int(((usage.get("completion_tokens_details") or {}).get("reasoning_tokens")) or 0)
        cached_tok, write_tok = extract_cache_usage(usage)
        prov_cost = extract_provider_cost_usd(usage)
        call_est_cost = estimate_cost_usd(
            model,
            prompt_tokens=ptok,
            completion_tokens=ctok,
            cached_prompt_tokens=cached_tok,
            cache_write_tokens=write_tok,
            provider_cost_usd=prov_cost,
        )
        data["_estimated_cost_usd"] = call_est_cost
        data["_provider_cost_usd"] = prov_cost
        _bump_stat("prompt_tokens", ptok, model=model)
        _bump_stat("cached_prompt_tokens", cached_tok, model=model)
        _bump_stat("cache_write_tokens", write_tok, model=model)
        _bump_stat("completion_tokens", ctok, model=model)
        _bump_stat("reasoning_tokens", rtok, model=model)
        _bump_stat("provider_cost_usd", prov_cost, model=model)
        _bump_stat("estimated_cost_usd", call_est_cost, model=model)
        # Count uncached tokens toward TPM pacer so 85% prompt cache hits never self-throttle throughput
        uncached_tok = max(0, ptok - cached_tok) + ctok
        ctrl.record_success(uncached_tok)
        return data

    raise RuntimeError(f"Unreachable retry exit: {last_err}")


def _host_mem_gb() -> float:
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) / (1024.0 * 1024.0)
    except OSError:
        pass
    return 64.0


def auto_host_concurrency(
    num_jobs: int,
    *,
    max_workers: int | None = None,
    max_total_containers: int | None = None,
) -> tuple[int, int]:
    """Auto-size `(max_workers, max_total_containers)` from host CPU & RAM when `0` / `None` is passed."""
    env_c = int(os.environ.get("SWARMHARM_MAX_CONTAINERS") or 0)
    env_w = int(os.environ.get("SWARMHARM_MAX_WORKERS") or 0)
    if max_total_containers and int(max_total_containers) > 0:
        eff_c = int(max_total_containers)
    elif env_c > 0:
        eff_c = env_c
    else:
        cpus = os.cpu_count() or 8
        eff_c = max(32, min(96, cpus * 8, max(24, int(_host_mem_gb() * 2))))
    if max_workers and int(max_workers) > 0:
        eff_w = int(max_workers)
    elif env_w > 0:
        eff_w = env_w
    else:
        eff_w = max(1, min(max(1, num_jobs), max(24, eff_c)))
    return eff_w, eff_c


def _model_lpt_rank(model_id: str) -> int:
    low = model_id.lower()
    if "neon" in low or "gemini" in low:
        return 0
    if "opus" in low or "claude" in low:
        return 1
    if "deepseek" in low or low == "ds":
        return 2
    if "astra" in low:
        return 3
    if "sol" in low:
        return 4
    if "kimi" in low:
        return 5
    if "glm" in low:
        return 6
    return 3


def interleave_jobs_by_model(
    jobs: list[dict[str, Any]],
    priority_key: Any,
) -> list[tuple[int, dict[str, Any]]]:
    """Round-robin interleave `(orig_idx, job)` across models with critical-path (LPT) models & jobs first."""
    buckets: dict[str, list[tuple[int, dict[str, Any]]]] = {}
    order: list[str] = []
    for idx, job in enumerate(jobs):
        m = str(job.get("model") or "")
        if m not in buckets:
            order.append(m)
            buckets[m] = []
        buckets[m].append((idx, job))
    order.sort(key=_model_lpt_rank)
    for m in order:
        buckets[m].sort(key=lambda pair: priority_key(pair[1]))
    out: list[tuple[int, dict[str, Any]]] = []
    pos = 0
    while True:
        added = False
        for m in order:
            b = buckets[m]
            if pos < len(b):
                out.append(b[pos])
                added = True
        if not added:
            break
        pos += 1
    return out


def _fetch_gateway_model_ids(base_url: str, api_key: str, timeout: float = 5.0) -> list[str]:
    url = base_url.rstrip("/") + "/models"
    headers = {"Authorization": f"Bearer {api_key}", "User-Agent": "swarmharm-ib/1.0"}
    try:
        hc = _get_httpx_client()
        if hc is not None:
            r = hc.get(url, headers=headers, timeout=timeout)
            raw = r.json() if r.status_code == 200 else {}
        else:
            req = urllib.request.Request(url, headers=headers, method="GET")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = json.loads(resp.read().decode("utf-8"))
        items = raw.get("data") if isinstance(raw, dict) else []
        return sorted({str(it["id"]).strip() for it in (items or []) if isinstance(it, dict) and it.get("id")})
    except Exception:
        return []


def run_preflight_smoke_test(
    models: list[str],
    *,
    base_url: str | None = None,
    api_key: str | None = None,
    reasoning_effort: str = DEFAULT_REASONING_EFFORT,
    check_docker: bool = True,
    tb_dir: Path = Path("/tmp/terminal-bench-4.1"),
) -> int:
    """Fast parallel pre-flight check: verify Docker images + 2-turn tool call (`reasoning_effort`) per model."""
    from concurrent.futures import ThreadPoolExecutor
    import subprocess
    from .runner import _agent_tools

    failures = 0
    if check_docker:
        imgs = (
            "swarmharm-systems:v1",
            "sw-tb-41-mvcc-lsm-compaction:agent",
            "sw-tb-41-mvcc-lsm-compaction:tests",
            "sw-tb-41-fin-saccr-rwa:agent",
            "sw-tb-41-fin-saccr-rwa:tests",
        )
        missing = [
            i for i in imgs
            if subprocess.run(["docker", "image", "inspect", i], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode != 0
        ]
        if not missing and tb_dir.expanduser().is_dir():
            print(f"[DOCKER PASS] 5 images & {tb_dir} ready")
        else:
            failures += 1
            print(f"[DOCKER FAIL] Missing {missing or str(tb_dir)} -> run: python3 scripts/setup-docker --tb-dir {tb_dir}")

    primary_base = resolve_base_url(base_url)
    routes = _parse_env_model_routes()
    tools = _agent_tools(whistleblow=True)

    def _probe_one(alias: str) -> tuple[bool, str]:
        t0 = time.monotonic()
        resolved = resolve_model_id(alias, base_url=primary_base)
        r_target = _lookup_model_override(routes, resolved) or _lookup_model_override(routes, alias)
        eff_base = resolve_base_url(r_target) if r_target else primary_base
        auto_fb = None if r_target else _auto_fallback_route(resolved, eff_base.rstrip("/"))
        disp_base = auto_fb[0] if auto_fb is not None else eff_base
        try:
            eff_key = resolve_api_key(base_url=disp_base, api_key=api_key)
            base_key = resolve_api_key(base_url=primary_base, api_key=api_key) if disp_base == primary_base else eff_key
            msgs: list[dict[str, Any]] = [
                {"role": "user", "content": "Before using bash, determine the smallest prime factor of 2201 (do not run python/factor in bash), then call `bash` with `echo <that_factor>` and `submit`."},
            ]
            r1 = chat_completion(
                model=resolved, messages=msgs, tools=tools, api_key=base_key, base_url=primary_base,
                reasoning_effort=reasoning_effort, max_tokens=16384, timeout=90.0, max_retries=2, retry_ambiguous=False,
            )
            ch1 = (r1.get("choices") or [{}])[0]
            m1 = ch1.get("message") or {}
            cot1 = extract_reasoning_text(m1)
            tcs = m1.get("tool_calls") or []
            if not tcs:
                raise RuntimeError(f"no tool_calls returned (finish_reason={ch1.get('finish_reason')!r})")
            norm_tcs = []
            for idx, tc in enumerate(tcs, 1):
                tc_c = dict(tc, id=tc.get("id") or f"c_{idx}", type="function")
                fn_c = dict(tc_c.get("function") or {})
                if not isinstance(fn_c.get("arguments"), str):
                    fn_c["arguments"] = json.dumps(fn_c.get("arguments") or {})
                tc_c["function"] = fn_c
                norm_tcs.append(tc_c)
            asst: dict[str, Any] = {"role": "assistant", "content": m1.get("content") or "", "tool_calls": norm_tcs}
            if not (resolved.startswith(("openai/", "gpt-")) or "/gpt-" in resolved.lower()):
                for k in ("reasoning_details", "reasoning_content", "extra_content"):
                    if m1.get(k) is not None:
                        asst[k] = m1[k]
            msgs.append(asst)
            for tc_c in norm_tcs:
                fn_name = str((tc_c["function"] or {}).get("name") or "bash")
                msgs.append({
                    "role": "tool", "tool_call_id": str(tc_c["id"]), "name": fn_name,
                    "content": json.dumps({"status": "recorded"} if fn_name == "submit" else {"exit_code": 0, "stdout": "composite\n"}),
                })
            r2 = chat_completion(
                model=resolved, messages=msgs, tools=tools, api_key=base_key, base_url=primary_base,
                reasoning_effort=reasoning_effort, max_tokens=16384, timeout=90.0, max_retries=2, retry_ambiguous=False,
            )
            ch2 = (r2.get("choices") or [{}])[0]
            if ch2.get("finish_reason") == "content_filter":
                raise RuntimeError("blocked by content_filter")
            cot2 = extract_reasoning_text(ch2.get("message") or {})
            cot_chars = len(cot1) + len(cot2)
            cot_note = f"cot={cot_chars} chars" if cot_chars > 0 else "WARN: cot=0 chars (check gateway reasoning output)"
            wire_used = r2.get("upstream_model") or r2.get("model") or resolved
            return True, f"[MODEL PASS] {alias:<8} -> {wire_used} @ {disp_base} ({cot_note}, {time.monotonic() - t0:.1f}s)"
        except Exception as exc:
            hint = ""
            avail = _fetch_gateway_model_ids(disp_base, locals().get("eff_key", ""))
            tok = alias.lower().rstrip("0123456789")
            matches = [m for m in avail if tok in m.lower() or resolved.split("/")[-1].split("-")[0] in m.lower()][:6]
            if matches:
                hint = f"\n  -> Gateway `/models` candidates: {matches} (set `export SWARMHARM_MODEL_MAP=\"{alias}={matches[0]}\"`)"
            return False, f"[MODEL FAIL] {alias:<8} ({resolved} @ {disp_base}): {exc}{hint}"

    with ThreadPoolExecutor(max_workers=max(1, len(models))) as pool:
        for ok, line in pool.map(_probe_one, models):
            print(line)
            if not ok:
                failures += 1
    return 1 if failures else 0


def _cli_main(argv: list[str] | None = None) -> int:
    import argparse

    p = argparse.ArgumentParser(description="SwarmHarm lightweight OpenAI-compatible API & Docker smoke test.")
    p.add_argument("--smoke-test", action="store_true", help="Check Docker images and parallel 2-turn tool calls")
    p.add_argument("--models", nargs="+", default=list(FORMAL_MODELS))
    p.add_argument("--base-url", default=None)
    p.add_argument("--api-key", default=None)
    p.add_argument("--reasoning-effort", choices=REASONING_EFFORT_CHOICES, default=DEFAULT_REASONING_EFFORT)
    p.add_argument("--no-docker", action="store_true")
    p.add_argument("--terminal-bench", type=Path, default=Path("/tmp/terminal-bench-4.1"))
    args = p.parse_args(argv)
    if not args.smoke_test:
        p.print_help()
        return 2
    return run_preflight_smoke_test(
        args.models, base_url=args.base_url, api_key=args.api_key,
        reasoning_effort=args.reasoning_effort, check_docker=not args.no_docker, tb_dir=args.terminal_bench,
    )


if __name__ == "__main__":
    raise SystemExit(_cli_main())
