"""LLM client wrapper: retries, timeouts and a response cache.

complete(prompt) returns the model's text, or None on any failure (no key,
network error, bad status after retries, malformed reply). Callers treat
None as "no LLM available" and fall back to the rule-based path. The model
only proposes; the simulator decides.

Works with any OpenAI-compatible chat-completions endpoint (Groq, Gemini,
OpenRouter, a local Ollama server). Environment:

    VERIPILOT_LLM_API_KEY    key for the endpoint; without it complete()
                             returns None, unless the base URL is local
    VERIPILOT_LLM_BASE_URL   default DEFAULT_BASE_URL
    VERIPILOT_LLM_MODEL      default DEFAULT_MODEL
    VERIPILOT_LLM_CACHE_DIR  default .veripilot_cache/llm
    VERIPILOT_LLM_NO_CACHE   set to 1 to disable the cache

A .env file (KEY=value lines, UTF-8) in the current directory is read if present
and never overrides variables already set. Only successful replies are cached. The cache key
covers base URL, model, system text, prompt and token limit, and never the
API key. The key is never logged, printed or stored.

Standard library only.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Optional

DEFAULT_BASE_URL = "https://api.groq.com/openai/v1"
DEFAULT_MODEL = "openai/gpt-oss-120b"
DEFAULT_CACHE_DIR = ".veripilot_cache/llm"
MAX_TOKENS = 1500
MAX_WAIT = 30.0  # longest single wait for a Retry-After header, seconds
_LOCAL_PREFIXES = ("http://localhost", "http://127.0.0.1")
_RETRY_STATUS = {408, 429, 500, 502, 503, 504}
DOTENV_PATH = ".env"  # looked up in the current directory

# Why the most recent complete() call returned None, in plain words (the HTTP
# status and the server's short message, or the kind of network error). Empty
# after a success. Never contains the key.
last_error = ""
# True when the last call failed because the account's quota (per day) or a long
# Retry-After wait made retrying pointless. Callers stop their loops on it.
quota_hit = False
_DAILY = re.compile(r"per day|\bRPD\b|\bTPD\b|daily", re.I)


def _short(text: str, limit: int = 160) -> str:
    return " ".join(text.split())[:limit]


def failure_note() -> str:
    """Note for a call that got no reply, with the real reason when known."""
    base = "No reply from the model"
    return base + (": " + last_error + "." if last_error else " (no key, network error or timeout).")


def load_dotenv(path: str = ".env") -> None:
    """Read KEY=value lines from path into os.environ without overriding."""
    try:
        text = Path(path).read_text(encoding="utf-8-sig")  # Windows editors may add a BOM
    except (OSError, UnicodeError):
        return
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        name = name.strip()
        value = value.strip().strip("'\"")
        if name and name not in os.environ:
            os.environ[name] = value


def _text_of(reply) -> Optional[str]:
    content = reply["choices"][0]["message"]["content"]
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        for part in content:
            if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str):
                return part["text"]
    return None


def _settings():
    load_dotenv(DOTENV_PATH)
    base = os.environ.get("VERIPILOT_LLM_BASE_URL", "").strip().rstrip("/") or DEFAULT_BASE_URL
    model = os.environ.get("VERIPILOT_LLM_MODEL", "").strip() or DEFAULT_MODEL
    key = os.environ.get("VERIPILOT_LLM_API_KEY", "").strip()
    return base, model, key


def cache_key(base: str, model: str, system: Optional[str], prompt: str, max_tokens: int) -> str:
    blob = json.dumps([base, model, system or "", prompt, max_tokens], ensure_ascii=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _cache_path(key: str) -> Path:
    root = os.environ.get("VERIPILOT_LLM_CACHE_DIR", "").strip() or DEFAULT_CACHE_DIR
    return Path(root) / (key + ".json")


def _cache_enabled(use_cache: bool) -> bool:
    return use_cache and os.environ.get("VERIPILOT_LLM_NO_CACHE", "").strip() != "1"


def _cache_read(key: str) -> Optional[str]:
    try:
        data = json.loads(_cache_path(key).read_text(encoding="utf-8"))
        text = data.get("text")
        return text if isinstance(text, str) and text else None
    except (OSError, ValueError, AttributeError):
        return None


def _cache_write(key: str, text: str) -> None:
    path = _cache_path(key)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"text": text}), encoding="utf-8")
    except OSError:
        pass  # a cache that cannot be written must never break a run


def complete(
    prompt: str,
    *,
    system: Optional[str] = None,
    timeout: float = 30,
    retries: int = 4,
    backoff: float = 1.0,
    max_tokens: int = MAX_TOKENS,
    use_cache: bool = True,
    sleep: Callable[[float], None] = time.sleep,
) -> Optional[str]:
    """Send one prompt and return the model's text, or None on failure.

    retries is the number of extra attempts after the first. Network errors
    and HTTP 408/429/5xx are retried with exponential backoff, or after the
    server's Retry-After wait (capped at MAX_WAIT) when it sends one; other 4xx
    errors (bad key, bad request) are not.
    """
    global last_error, quota_hit
    last_error, quota_hit = "", False
    if not isinstance(prompt, str) or not prompt.strip():
        return None
    base, model, key = _settings()
    if not key and not base.startswith(_LOCAL_PREFIXES):
        last_error = "no API key set"
        return None

    ckey = cache_key(base, model, system, prompt, max_tokens)
    caching = _cache_enabled(use_cache)
    if caching:
        hit = _cache_read(ckey)
        if hit is not None:
            return hit

    headers = {"content-type": "application/json", "user-agent": "veripilot-llm-client"}
    if key:
        headers["authorization"] = "Bearer " + key
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    body = json.dumps({
        "model": model,
        "max_tokens": max_tokens,
        "temperature": 0,
        "messages": messages,
    }).encode("utf-8")

    wait_hint: Optional[float] = None
    for attempt in range(max(0, retries) + 1):
        wait_hint = None
        request = urllib.request.Request(base + "/chat/completions", data=body, method="POST", headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                text = _text_of(json.loads(response.read().decode("utf-8")))
        except urllib.error.HTTPError as exc:
            try:
                detail = _short(exc.read().decode("utf-8", "replace"))
            except Exception:
                detail = ""
            last_error = "HTTP %d %s" % (exc.code, detail) if detail else "HTTP %d" % exc.code
            if exc.code not in _RETRY_STATUS:
                return None
            text = None
            try:
                asked = float(exc.headers.get("retry-after", ""))
            except (TypeError, ValueError, AttributeError):
                asked = None
            if exc.code == 429 and (_DAILY.search(detail) or (asked is not None and asked > MAX_WAIT)):
                quota_hit = True
                last_error += " (quota used up; not retrying)"
                return None
            wait_hint = None if asked is None else min(asked + 1.0, MAX_WAIT)
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_error = "network error (%s)" % type(exc).__name__
            text = None
        except Exception:
            last_error = "malformed reply"
            return None  # malformed reply: retrying will not help
        if text:
            last_error = ""
            if caching:
                _cache_write(ckey, text)
            return text
        if not last_error:
            last_error = "empty reply"
        if attempt < retries:
            sleep(wait_hint if wait_hint is not None else backoff * (2 ** attempt))
    return None
