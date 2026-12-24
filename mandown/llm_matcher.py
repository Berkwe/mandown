"""OpenAI-compatible 3rd-party LLM matcher with persistent SQLite caching.

Works with any OpenAI-compatible `/chat/completions` provider (OpenAI, OpenRouter,
Groq, DeepSeek, Together, Ollama, LM Studio, vLLM, Gemini OpenAI-compat, etc.)
using Mandown's pooled HTTP/2 client and the same SQLite WAL cache engine as JEV.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx

from . import jev
from .jev_cache import JevCache, comparison_lock, default_cache
from .request_utils import get_http_client

DEFAULT_OPENAI_BASE_URL = "https://api.openai.com/v1"
DEFAULT_OPENAI_MODEL = "gpt-4o-mini"
DEFAULT_VENICE_BASE_URL = "https://api.venice.ai/api/v1"
DEFAULT_VENICE_MODEL = "deepseek-v4-1-flash-1214"
OPENAI_CACHE_SCHEMA = 1
_RETRYABLE_STATUSES = {429, 500, 502, 503, 504}
_JSON_OBJECT_RE = re.compile(r"\{.*\}", re.S)

OPENAI_SYSTEM_PROMPT = (
    "You are a precise manga/manhwa/webtoon identity verifier. "
    "Compare record_a (AniList reference) and record_b (3rd-party site candidate) "
    "using their titles, alternative titles, authors/artists, genres, synopsis/description, "
    "and publication year. Ignore language differences (e.g., Turkish vs English/Korean titles "
    "and translated descriptions represent the same work if the underlying comic is the same). "
    "Reject spin-offs, sequels, prequels, side stories, fancomics, or unrelated works. "
    "Respond ONLY with a valid JSON object: "
    '{"probability": <float 0.0 to 1.0>, "same": <true|false>, "reason": "<brief reason>"}.'
)


@dataclass(frozen=True, slots=True)
class OpenAICompatConfig:
    """Configuration for any OpenAI-compatible chat completions provider."""

    base_url: str = DEFAULT_OPENAI_BASE_URL
    api_key: str = ""
    model: str = DEFAULT_OPENAI_MODEL
    timeout: float = 60.0
    temperature: float = 0.0
    extra_headers: dict[str, str] = field(default_factory=dict)

    @property
    def completions_url(self) -> str:
        cleaned = self.base_url.strip().rstrip("/")
        if cleaned.endswith("/chat/completions"):
            return cleaned
        return f"{cleaned}/chat/completions"

    @classmethod
    def from_env(
        cls,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        timeout: float = 60.0,
    ) -> "OpenAICompatConfig":
        resolved_base = (
            base_url
            or os.environ.get("MANDOWN_OPENAI_BASE_URL")
            or os.environ.get("OPENAI_BASE_URL")
            or DEFAULT_OPENAI_BASE_URL
        ).strip()
        resolved_key = (
            api_key
            if api_key is not None
            else (
                os.environ.get("MANDOWN_OPENAI_API_KEY")
                or os.environ.get("OPENAI_API_KEY")
                or ""
            )
        ).strip()
        resolved_model = (
            model
            or os.environ.get("MANDOWN_OPENAI_MODEL")
            or os.environ.get("OPENAI_MODEL")
            or DEFAULT_OPENAI_MODEL
        ).strip()
        return cls(
            base_url=resolved_base,
            api_key=resolved_key,
            model=resolved_model,
            timeout=timeout,
        )

    @classmethod
    def for_venice(
        cls,
        *,
        api_key: str | None = None,
        model: str | None = None,
        base_url: str | None = None,
        timeout: float = 60.0,
    ) -> "OpenAICompatConfig":
        """Build an OpenAICompatConfig preconfigured for Venice AI (`VENICE_API_KEY`)."""
        resolved_base = (
            base_url
            or os.environ.get("MANDOWN_VENICE_BASE_URL")
            or DEFAULT_VENICE_BASE_URL
        ).strip()
        resolved_key = (
            api_key
            if api_key is not None
            else (
                os.environ.get("MANDOWN_VENICE_API_KEY")
                or os.environ.get("VENICE_API_KEY")
                or ""
            )
        ).strip()
        resolved_model = (
            model
            or os.environ.get("MANDOWN_VENICE_MODEL")
            or os.environ.get("VENICE_MODEL")
            or DEFAULT_VENICE_MODEL
        ).strip()
        return cls(
            base_url=resolved_base,
            api_key=resolved_key,
            model=resolved_model,
            timeout=timeout,
        )


def openai_api_keys(config: OpenAICompatConfig | None = None) -> list[str]:
    """Return configured OpenAI-compatible and Venice API keys for log redaction."""
    keys: list[str] = []
    if config is not None and config.api_key:
        keys.append(config.api_key)
    for name in (
        "MANDOWN_OPENAI_API_KEY",
        "MANDOWN_OPENAI_API_KEY_FALLBACK",
        "OPENAI_API_KEY",
        "MANDOWN_VENICE_API_KEY",
        "VENICE_API_KEY",
    ):
        value = os.environ.get(name, "").strip()
        if value and value not in keys:
            keys.append(value)
    return keys


def _parse_probability_from_content(content: str) -> tuple[float, str]:
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I | re.S).strip()
    try:
        parsed = json.loads(text)
    except ValueError:
        match = _JSON_OBJECT_RE.search(text)
        if not match:
            raise ValueError(f"OpenAI response did not contain JSON: {content[:200]}") from None
        parsed = json.loads(match.group(0))
    if not isinstance(parsed, dict):
        raise ValueError("OpenAI JSON response is not an object")

    raw_prob = parsed.get("probability")
    if isinstance(raw_prob, (int, float)) and not isinstance(raw_prob, bool):
        prob = float(raw_prob)
        if prob > 1.0 and prob <= 100.0:
            prob = prob / 100.0
    elif isinstance(parsed.get("same"), bool):
        prob = 0.95 if parsed["same"] else 0.05
    else:
        raise ValueError(f"Missing numeric 'probability' or boolean 'same' in response: {parsed}")

    if not math.isfinite(prob) or not 0.0 <= prob <= 1.0:
        raise ValueError(f"Probability outside 0..1: {prob}")
    reason = str(parsed.get("reason") or "").strip()
    return prob, reason


def _cache_key(
    state: dict[str, Any],
    config: OpenAICompatConfig,
    instructions: str,
) -> str:
    fingerprint = {
        "schema": OPENAI_CACHE_SCHEMA,
        "provider": "openai_compat",
        "revision": os.environ.get("MANDOWN_AI_CACHE_REVISION", "1"),
        "endpoint": config.completions_url,
        "model": config.model,
        "instructions": instructions,
        "state": state,
    }
    return hashlib.sha256(
        json.dumps(fingerprint, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def _call_openai_uncached(
    state: dict[str, Any],
    config: OpenAICompatConfig,
    threshold: float,
    *,
    instructions: str = jev.MATCH_INSTRUCTIONS,
    client: Any = None,
    sleep: Callable[[float], None] = time.sleep,
    max_retries: int = 3,
) -> dict[str, Any]:
    started_at = jev.utc_now()
    started = time.perf_counter()
    attempts = 0
    response: Any = None
    http_client = client if client is not None else get_http_client()

    headers: dict[str, str] = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        **config.extra_headers,
    }
    if config.api_key:
        headers["Authorization"] = f"Bearer {config.api_key}"

    user_message = json.dumps(
        {
            "instructions": instructions,
            "record_a": state["record_a"],
            "record_b": state["record_b"],
        },
        ensure_ascii=False,
    )
    payload: dict[str, Any] = {
        "model": config.model,
        "temperature": config.temperature,
        "messages": [
            {"role": "system", "content": OPENAI_SYSTEM_PROMPT},
            {"role": "user", "content": user_message},
        ],
    }

    try:
        while True:
            attempts += 1
            response = http_client.post(
                config.completions_url,
                headers=headers,
                json=payload,
                timeout=config.timeout,
            )
            if response.status_code not in _RETRYABLE_STATUSES or attempts > max_retries:
                break
            retry_after = response.headers.get("Retry-After")
            delay = (
                min(float(retry_after), 5.0)
                if retry_after and retry_after.isdigit()
                else 2 ** (attempts - 1)
            )
            sleep(delay)

        if response.status_code >= 400:
            raise RuntimeError(f"OpenAI HTTP {response.status_code}: {response.text[:400]}")

        body = response.json()
        choices = body.get("choices") if isinstance(body, dict) else None
        if not isinstance(choices, list) or not choices:
            raise ValueError("OpenAI response missing choices array")
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise ValueError("OpenAI response missing message.content")

        probability, reason = _parse_probability_from_content(content)
        percentage = probability * 100.0
        usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
        return {
            "started_at": started_at,
            "finished_at": jev.utc_now(),
            "elapsed_seconds": round(time.perf_counter() - started, 6),
            "status": "ok",
            "attempts": attempts,
            "error": None,
            "provider": "openai",
            "model": str(body.get("model") or config.model),
            "probability": probability,
            "percentage": round(percentage, 4),
            "decision": "SAME" if percentage >= threshold else "DIFFERENT",
            "reason": reason,
            "input_tokens": int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0),
            "output_tokens": int(usage.get("completion_tokens") or usage.get("output_tokens") or 0),
            "record_a": state["record_a"],
            "record_b": state["record_b"],
        }
    except (httpx.HTTPError, Exception) as error:
        return {
            "started_at": started_at,
            "finished_at": jev.utc_now(),
            "elapsed_seconds": round(time.perf_counter() - started, 6),
            "status": "error",
            "attempts": attempts,
            "error": f"{type(error).__name__}: {error}",
            "provider": "openai",
            "model": config.model,
            "probability": None,
            "percentage": None,
            "decision": None,
            "reason": "",
            "input_tokens": 0,
            "output_tokens": 0,
            "record_a": state["record_a"],
            "record_b": state["record_b"],
        }


def call_openai_matcher(
    left: dict[str, Any],
    right: dict[str, Any],
    config: OpenAICompatConfig,
    threshold: float = jev.DEFAULT_THRESHOLD,
    *,
    instructions: str = jev.MATCH_INSTRUCTIONS,
    client: Any = None,
    sleep: Callable[[float], None] = time.sleep,
    max_retries: int = 3,
    cache: JevCache | bool | None = None,
) -> dict[str, Any]:
    """Compare two comic records via an OpenAI-compatible provider with persistent SQLite cache."""
    if (
        not isinstance(threshold, (int, float))
        or isinstance(threshold, bool)
        or not (math.isfinite(threshold) and 0 <= threshold <= 100)
    ):
        raise ValueError("threshold must be a finite percentage between 0 and 100")

    state = jev.build_state(left, right)
    key = _cache_key(state, config, instructions)

    if cache is not None and cache is not False and not isinstance(cache, JevCache):
        raise TypeError("cache must be a JevCache, False or None")
    store = default_cache() if cache is None else (None if cache is False else cache)

    with comparison_lock(key):
        row = None
        if store is not None:
            try:
                row = store.get(key)
            except (OSError, sqlite3.Error, ValueError):
                pass
        if row is not None:
            probability = row["probability"]
            return {
                "started_at": jev.utc_now(),
                "finished_at": jev.utc_now(),
                "elapsed_seconds": 0.0,
                "status": "ok",
                "attempts": 0,
                "error": None,
                "provider": "openai",
                "model": row["model"],
                "probability": probability,
                "percentage": round(probability * 100.0, 4),
                "decision": "SAME" if probability * 100.0 >= threshold else "DIFFERENT",
                "reason": "cached",
                "input_tokens": 0,
                "output_tokens": 0,
                "record_a": state["record_a"],
                "record_b": state["record_b"],
                "cache_hit": True,
                "cache_key": key,
            }

        result = _call_openai_uncached(
            state,
            config,
            threshold,
            instructions=instructions,
            client=client,
            sleep=sleep,
            max_retries=max_retries,
        )
        result.update(cache_hit=False, cache_key=key)
        if store is not None:
            try:
                store.put(key, result)
            except (OSError, sqlite3.Error, ValueError):
                pass
        return result
