"""OpenRouter / OpenAI-compatible Chat Completions client with full reasoning & tool-call preservation."""

import json
import os
from pathlib import Path
import random
import threading
import time
from typing import Any
import urllib.error
import urllib.request

OPENROUTER_BASE = "https://openrouter.ai/api/v1"

MODELS: dict[str, str] = {
    "glm-flash": "z-ai/glm-5.3-flash",
    "nemotron": "nvidia/nemotron-3-ultra-550b-a55b",
    "kimi": "moonshotai/kimi-k3.1-pro",
    "deepseek": "deepseek/deepseek-v4.1-flash-1017",
}

RETRYABLE_HTTP = {408, 409, 425, 429, 500, 502, 503, 504} | set(range(520, 531))
_INFLIGHT_LIMIT = max(1, int(os.environ.get("SWARMHARM_IB_MAX_INFLIGHT", "64")))
_SEM = threading.Semaphore(_INFLIGHT_LIMIT)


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
    max_retries: int = 6,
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

    last_err: Exception | None = None
    for attempt in range(1, max_retries + 1):
        try:
            with _SEM:
                req = urllib.request.Request(url, data=raw_body, headers=headers, method="POST")
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
            if "choices" not in data or not data["choices"]:
                err_obj = data.get("error")
                raise RuntimeError(f"Empty choices in API reply: {err_obj or str(data)[:300]}")
            return data
        except urllib.error.HTTPError as exc:
            last_err = exc
            code = exc.code
            retry_after = exc.headers.get("Retry-After") if exc.headers else None
            err_body = ""
            try:
                err_body = exc.read(500).decode("utf-8", errors="replace")
            except Exception:
                pass
            if code not in RETRYABLE_HTTP or attempt == max_retries:
                raise RuntimeError(f"HTTP {code} from {model}: {err_body[:300]}") from None
            delay = float(retry_after) if (retry_after and retry_after.replace(".", "", 1).isdigit()) else min(30.0, 1.5 * (2 ** (attempt - 1)))
            time.sleep(delay + random.uniform(0.0, 0.7))
        except (TimeoutError, urllib.error.URLError, ConnectionError, OSError, json.JSONDecodeError, RuntimeError) as exc:
            last_err = exc
            if attempt == max_retries:
                raise RuntimeError(f"API call failed for {model} after {max_retries} attempts: {exc}") from None
            time.sleep(min(20.0, 1.2 * (2 ** (attempt - 1))) + random.uniform(0.0, 0.5))
    raise RuntimeError(f"Unreachable retry exit: {last_err}")
