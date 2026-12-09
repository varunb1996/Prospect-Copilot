"""OpenRouter client (OpenAI-compatible) with JSON validation, retries, backoff and caching.

- Asks for JSON (response_format=json_object where supported, plus prompt instructions).
- Extracts JSON robustly (code fences, leading prose, <think> blocks).
- Validates with pydantic; on failure retries once, telling the model what was wrong.
- Backs off on 429/5xx (honours Retry-After), then tries fallback free models.
- Caches every raw response on disk, keyed by primary model + messages + params.
"""
from __future__ import annotations

import json
import re
import time
from typing import Any, TypeVar, get_origin

from pydantic import BaseModel, ValidationError, ValidationInfo, field_validator

from . import settings
from .cache import FileCache
from .logging_setup import get_logger

log = get_logger("llm")
T = TypeVar("T", bound=BaseModel)

BASE_URL = "https://openrouter.ai/api/v1"


class LLMError(RuntimeError):
    pass


class LLMJSONError(LLMError):
    pass


class LLMQuotaError(LLMError):
    """Daily free-tier quota exhausted: retrying won't help until it resets."""


class LLMModel(BaseModel):
    """Base for LLM output schemas: free models often emit null for empty strings/lists."""

    @field_validator("*", mode="before")
    @classmethod
    def _null_to_empty(cls, v: Any, info: ValidationInfo) -> Any:
        if v is None and info.field_name:
            ann = cls.model_fields[info.field_name].annotation
            if ann is str:
                return ""
            if get_origin(ann) is list:
                return []
        return v


# ---------------------------------------------------------------- JSON parsing
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)
_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)


def _first_balanced(text: str) -> str | None:
    """Return the first balanced {...} or [...] block, respecting JSON strings."""
    start = None
    stack: list[str] = []
    in_str = False
    esc = False
    for i, ch in enumerate(text):
        if start is None:
            if ch in "{[":
                start = i
                stack.append("}" if ch == "{" else "]")
            continue
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]":
            if not stack or ch != stack[-1]:
                return None
            stack.pop()
            if not stack:
                return text[start : i + 1]
    return None


def extract_json(text: str | None) -> Any:
    """Parse JSON from an LLM reply. Raises ValueError if none can be found."""
    if not text or not text.strip():
        raise ValueError("empty response")
    cleaned = _THINK_RE.sub("", text).strip()
    candidates = [cleaned]
    candidates += [m.strip() for m in _FENCE_RE.findall(cleaned)]
    block = _first_balanced(cleaned)
    if block:
        candidates.append(block)
    last_err: Exception | None = None
    for cand in candidates:
        try:
            return json.loads(cand)
        except json.JSONDecodeError as e:
            last_err = e
            # Tolerate trailing commas, a common small-model mistake
            try:
                return json.loads(re.sub(r",\s*([}\]])", r"\1", cand))
            except json.JSONDecodeError:
                pass
    raise ValueError(f"no valid JSON found: {last_err}")


def parse_model(text: str | None, schema: type[T]) -> T:
    """extract_json + pydantic validation. Raises ValueError with a readable message."""
    data = extract_json(text)
    if isinstance(data, list) and len(data) == 1 and isinstance(data[0], dict):
        data = data[0]
    try:
        return schema.model_validate(data)
    except ValidationError as e:
        raise ValueError(f"JSON did not match schema: {e.errors(include_url=False)}") from e


# ---------------------------------------------------------------- client
class LLMClient:
    def __init__(
        self,
        model: str | None = None,
        fallbacks: list[str] | None = None,
        api_key: str | None = None,
        cache: FileCache | None = None,
        max_attempts_per_model: int = 4,
        min_interval_s: float = 3.5,
    ):
        self.model = model or settings.model()
        self.fallbacks = fallbacks if fallbacks is not None else settings.fallback_models()
        self.api_key = api_key or settings.api_key()
        self.cache = cache or FileCache("llm")
        self.max_attempts = max_attempts_per_model
        self.reasoning = settings.get_setting("OPENROUTER_REASONING", "off").lower() in ("on", "true", "1")
        self.min_interval_s = min_interval_s  # free tier is ~20 req/min
        self._last_call = 0.0
        self._client = None
        self.calls = 0
        self.cache_hits = 0

    @property
    def client(self):
        if self._client is None:
            if not self.api_key:
                raise LLMError("OPENROUTER_API_KEY is not set (.env or Streamlit secrets)")
            from openai import OpenAI

            self._client = OpenAI(
                base_url=BASE_URL,
                api_key=self.api_key,
                timeout=120,
                max_retries=0,  # we do our own backoff
                default_headers={"X-Title": "Prospect Copilot"},
            )
        return self._client

    def _throttle(self) -> None:
        wait = self.min_interval_s - (time.time() - self._last_call)
        if wait > 0:
            time.sleep(wait)
        self._last_call = time.time()

    def _call_model(self, model: str, messages: list[dict], json_mode: bool, temperature: float, max_tokens: int) -> str:
        import openai

        use_rf = json_mode
        # Reasoning models can burn the whole token budget "thinking" and return empty content.
        use_reasoning_off = not self.reasoning
        empty_replies = 0
        for attempt in range(self.max_attempts):
            self._throttle()
            try:
                kwargs: dict[str, Any] = dict(model=model, messages=messages, temperature=temperature, max_tokens=max_tokens)
                if use_rf:
                    kwargs["response_format"] = {"type": "json_object"}
                if use_reasoning_off:
                    kwargs["extra_body"] = {"reasoning": {"enabled": False}}
                resp = self.client.chat.completions.create(**kwargs)
                self.calls += 1
                if not resp.choices:
                    raise LLMError(f"no choices returned: {getattr(resp, 'error', '')}")
                choice = resp.choices[0]
                content = choice.message.content or ""
                if not content.strip():
                    empty_replies += 1
                    log.warning("Empty reply from %s (finish_reason=%s)", model, choice.finish_reason)
                    if empty_replies >= 2:
                        raise LLMError(f"{model} returned empty content twice")
                    continue
                return content
            except openai.RateLimitError as e:
                msg = str(e)
                if "per-day" in msg or "per day" in msg.lower():
                    raise LLMQuotaError(f"Daily free quota exhausted on {model}: {msg[:200]}") from e
                wait = _retry_after(e) or min(60.0, 5.0 * 2**attempt)
                log.warning("429 from %s (attempt %d/%d), backing off %.0fs", model, attempt + 1, self.max_attempts, wait)
                time.sleep(wait)
            except openai.BadRequestError as e:
                if use_rf and "response_format" in str(e).lower():
                    log.info("%s rejected response_format; retrying with prompt-only JSON", model)
                    use_rf = False
                    continue
                if use_reasoning_off and "reasoning" in str(e).lower():
                    use_reasoning_off = False
                    continue
                raise LLMError(f"Bad request to {model}: {e}") from e
            except (openai.APIConnectionError, openai.APITimeoutError, openai.InternalServerError) as e:
                wait = min(30.0, 3.0 * 2**attempt)
                log.warning("Transient error from %s: %s; retrying in %.0fs", model, type(e).__name__, wait)
                time.sleep(wait)
            except openai.APIStatusError as e:
                if e.status_code in (402, 404):  # no credits / model gone: move to fallback
                    raise LLMError(f"{model} unavailable ({e.status_code}): {e}") from e
                wait = min(30.0, 3.0 * 2**attempt)
                log.warning("HTTP %s from %s; retrying in %.0fs", e.status_code, model, wait)
                time.sleep(wait)
        raise LLMError(f"{model}: gave up after {self.max_attempts} attempts")

    def chat(
        self,
        messages: list[dict],
        json_mode: bool = True,
        temperature: float = 0.2,
        max_tokens: int = 1500,
        use_cache: bool = True,
    ) -> str:
        key = {"model": self.model, "messages": messages, "json": json_mode, "t": temperature, "mt": max_tokens}
        if use_cache:
            hit = self.cache.get_json(key)
            if hit is not None:
                self.cache_hits += 1
                return hit["content"]
        errors = []
        for model in [self.model, *self.fallbacks]:
            try:
                content = self._call_model(model, messages, json_mode, temperature, max_tokens)
                if use_cache and content:
                    self.cache.set_json(key, {"content": content, "answered_by": model, "ts": time.time()})
                return content
            except LLMQuotaError:
                raise
            except LLMError as e:
                log.warning("Model %s failed: %s", model, e)
                errors.append(str(e))
        raise LLMError("All models failed: " + " | ".join(errors))

    def complete_json(self, messages: list[dict], schema: type[T], **kw) -> T:
        """Call the LLM, validate JSON against `schema`, retry once with the error on failure."""
        content = self.chat(messages, json_mode=True, **kw)
        try:
            return parse_model(content, schema)
        except ValueError as e:
            log.info("Invalid JSON from LLM (%s); retrying once", str(e)[:200])
            retry_msgs = messages + [
                {"role": "assistant", "content": content or ""},
                {
                    "role": "user",
                    "content": f"That reply was invalid: {str(e)[:500]}\nReturn ONLY one valid JSON object matching the requested schema. No prose, no code fences.",
                },
            ]
            content2 = self.chat(retry_msgs, json_mode=True, **kw)
            try:
                return parse_model(content2, schema)
            except ValueError as e2:
                raise LLMJSONError(f"Invalid JSON after retry: {e2}") from e2


def _retry_after(e: Exception) -> float | None:
    try:
        hdrs = e.response.headers  # type: ignore[attr-defined]
        val = hdrs.get("retry-after")
        if val:
            return min(90.0, float(val))
        reset = hdrs.get("x-ratelimit-reset")
        if reset:  # epoch ms
            return max(1.0, min(90.0, float(reset) / 1000 - time.time()))
    except Exception:
        pass
    return None


def key_status(api_key: str | None = None) -> dict | None:
    """Free-model daily quota for the key, e.g. {"used": 23, "limit": 50, "remaining": 27}."""
    import requests

    key = api_key or settings.api_key()
    if not key:
        return None
    try:
        r = requests.get(f"{BASE_URL}/key", headers={"Authorization": f"Bearer {key}"}, timeout=10)
        r.raise_for_status()
        return r.json().get("data", {}).get("free_model_daily_requests")
    except Exception:
        return None


def schema_hint(schema: type[BaseModel]) -> str:
    """Compact JSON schema to paste into prompts."""
    return json.dumps(schema.model_json_schema(), separators=(",", ":"))
