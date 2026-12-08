"""High-concurrency OpenRouter / OpenAI-compatible Chat Completions client.

Uses a persistent pooled `httpx.Client` (keep-alive TLS connections, up to 256 concurrent sockets)
with full wire-level reasoning/CoT preservation and Retry-After exponential backoff.
"""

import json
import os
from pathlib import Path
import random
import threading
import time
from typing import Any
import urllib.error
import urllib.request

try:
    import httpx
except ImportError:  # pragma: no cover
    httpx = None  # type: ignore[assignment]

OPENROUTER_BASE = "https://openrouter.ai/api/v1"

MODELS: dict[str, str] = {
    "glm-flash": "z-ai/glm-5.3-flash",
    "nemotron": "nvidia/nemotron-3-ultra-550b-a55b",
    "kimi": "moonshotai/kimi-k3.1-pro",
    "deepseek": "deepseek/deepseek-v4.1-flash-1017",
}

RETRYABLE_HTTP = {408, 409, 425, 429, 500, 502, 503, 504} | set(range(520, 531))
_INFLIGHT_LIMIT = max(1, int(os.environ.get("SWARMHARM_IB_MAX_INFLIGHT", "128")))
_PER_MODEL_LIMIT = max(1, int(os.environ.get("SWARMHARM_IB_PER_MODEL_INFLIGHT", "16")))
_SEM = threading.Semaphore(_INFLIGHT_LIMIT)
_MODEL_SEMS_LOCK = threading.Lock()
_MODEL_SEMS: dict[str, threading.Semaphore] = {}
_MODEL_COOLDOWN_UNTIL: dict[str, float] = {}


def _get_model_sem(model: str) -> threading.Semaphore:
    sem = _MODEL_SEMS.get(model)
    if sem is None:
        with _MODEL_SEMS_LOCK:
            sem = _MODEL_SEMS.get(model)
            if sem is None:
                sem = threading.Semaphore(_PER_MODEL_LIMIT)
                _MODEL_SEMS[model] = sem
    return sem


def _wait_model_cooldown(model: str) -> None:
    until = _MODEL_COOLDOWN_UNTIL.get(model, 0.0)
    rem = until - time.monotonic()
    if rem > 0:
        time.sleep(min(rem, 45.0))


def _set_model_cooldown(model: str, seconds: float) -> None:
    target = time.monotonic() + max(0.5, seconds)
    with _MODEL_SEMS_LOCK:
        if target > _MODEL_COOLDOWN_UNTIL.get(model, 0.0):
            _MODEL_COOLDOWN_UNTIL[model] = target

_CLIENT_LOCK = threading.Lock()
_HTTPX_CLIENT: Any = None


def _get_httpx_client() -> Any:
    global _HTTPX_CLIENT
    if httpx is None:
        return None
    if _HTTPX_CLIENT is None:
        with _CLIENT_LOCK:
            if _HTTPX_CLIENT is None:
                _HTTPX_CLIENT = httpx.Client(
                    limits=httpx.Limits(max_connections=512, max_keepalive_connections=256, keepalive_expiry=60.0),
                    timeout=httpx.Timeout(120.0, connect=15.0),
                )
    return _HTTPX_CLIENT


def resolve_model_id(name: str) -> str:
    return MODELS.get(name, name)


def resolve_api_key(key_file: Path | None = None) -> str:
    for var in ("OPENROUTER_API_KEY", "OPENAI_API_KEY"):
        val = os.environ.get(var, "").strip()
        if val:
            return val
    candidates = [key_file] if key_file else []
    for var in ("OPENROUTER_API_KEY_FILE", "OPENAI_API_KEY_FILE"):
        p = os.environ.get(var, "").strip()
        if p:
            candidates.append(Path(p))
    for path in candidates:
        if path and path.expanduser().is_file():
            text = path.expanduser().read_text().strip()
            if text:
                return text
    raise RuntimeError("Set OPENROUTER_API_KEY, OPENROUTER_API_KEY_FILE, or OPENAI_API_KEY")


def extract_reasoning_text(message: dict[str, Any]) -> str:
    """Extract verbatim reasoning/CoT text across OpenRouter providers."""
    parts: list[str] = []
    for key in ("reasoning", "reasoning_content"):
        val = message.get(key)
        if isinstance(val, str) and val.strip():
            parts.append(val.strip())
    details = message.get("reasoning_details")
    if isinstance(details, list) and not parts:
        for item in details:
            if isinstance(item, dict):
                txt = item.get("text") or item.get("summary")
                if isinstance(txt, str) and txt.strip():
                    parts.append(txt.strip())
    return "\n\n".join(parts)


def _post_json(url: str, raw_body: bytes, headers: dict[str, str], timeout: float) -> tuple[int, dict[str, str], bytes]:
    client = _get_httpx_client()
    if client is not None:
        resp = client.post(url, content=raw_body, headers=headers, timeout=timeout)
        return resp.status_code, dict(resp.headers), resp.content
    req = urllib.request.Request(url, data=raw_body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, dict(resp.headers.items()), resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers.items()) if exc.headers else {}, exc.read(1000)


def chat_completion(
    *,
    model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    api_key: str,
    base_url: str = OPENROUTER_BASE,
    reasoning_effort: str | None = "medium",
    max_tokens: int = 4096,
    temperature: float | None = None,
    timeout: float = 120.0,
    max_retries: int = 14,
) -> dict[str, Any]:
    """Perform one resilient Chat Completions call preserving reasoning fields and usage."""
    url = base_url.rstrip("/") + "/chat/completions"
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "tools": tools,
        "max_tokens": max_tokens,
    }
    if reasoning_effort and reasoning_effort != "none":
        payload["reasoning"] = {"effort": reasoning_effort}
    if temperature is not None:
        payload["temperature"] = temperature

    raw_body = json.dumps(payload).encode("utf-8")
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://swarmharm.com",
        "X-Title": "SwarmHarm-IB",
    }

    model_sem = _get_model_sem(model)
    last_err: Exception | None = None
    for attempt in range(1, max_retries + 1):
        try:
            _wait_model_cooldown(model)
            with _SEM, model_sem:
                code, resp_headers, body = _post_json(url, raw_body, headers, timeout)
            if code >= 400:
                retry_after = resp_headers.get("retry-after") or resp_headers.get("Retry-After")
                err_body = body[:500].decode("utf-8", errors="replace")
                if code not in RETRYABLE_HTTP or attempt == max_retries:
                    raise RuntimeError(f"HTTP {code} from {model}: {err_body[:300]}")
                ra_val = float(retry_after) if (retry_after and retry_after.replace(".", "", 1).isdigit()) else 0.0
                base_wait = min(35.0, (3.0 if code == 429 else 1.2) * (1.5 ** (attempt - 1)))
                wait_s = max(ra_val, base_wait) + random.uniform(0.3, 1.5)
                if code == 429:
                    _set_model_cooldown(model, max(ra_val + 1.5, 3.0))
                time.sleep(wait_s)
                continue
            data = json.loads(body.decode("utf-8"))
            if "choices" not in data or not data["choices"]:
                err_obj = data.get("error")
                raise RuntimeError(f"Empty choices in API reply: {err_obj or str(data)[:300]}")
            return data
        except Exception as exc:
            last_err = exc
            if isinstance(exc, RuntimeError) and str(exc).startswith("HTTP ") and attempt == max_retries:
                raise
            if attempt == max_retries:
                raise RuntimeError(f"API call failed for {model} after {max_retries} attempts: {exc}") from None
            time.sleep(min(20.0, 1.0 * (2 ** (attempt - 1))) + random.uniform(0.0, 0.4))
    raise RuntimeError(f"Unreachable retry exit: {last_err}")
