"""Provider calls via LiteLLM's completion layer with our own timeouts and usage handling (R1)."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

import litellm

from aiswap.config import Settings
from aiswap.models import Account


class UpstreamError(Exception):
    """A pre-first-byte upstream failure — failover trigger."""

    def __init__(self, reason: str, headers: dict[str, str] | None = None) -> None:
        self.reason = reason
        self.headers = headers or {}
        super().__init__(reason)


def uses_chatgpt(account: Account) -> bool:
    return account.kind == "oauth_subscription" and account.provider == "chatgpt"


def uses_claude_cli(account: Account) -> bool:
    return account.kind == "oauth_subscription" and account.provider == "claude-cli"


def resolve_served_model(account: Account, requested_model: str) -> str:
    """LiteLLM model id for the account. Custom base URLs speak raw OpenAI-compatible names."""
    if account.base_url_override:
        return requested_model
    if account.provider == "openai":
        return requested_model
    return f"{account.provider}/{requested_model}"


FORWARDED_PARAMS = (
    "temperature",
    "top_p",
    "max_tokens",
    "max_completion_tokens",
    "tools",
    "tool_choice",
    "parallel_tool_calls",
    "response_format",
    "stop",
    "seed",
    "presence_penalty",
    "frequency_penalty",
    "reasoning_effort",
)


def _without_cache_markers(value: Any) -> Any:
    """Prompt-cache markers (`cache_control`) are Anthropic's; other providers cache by prefix on their own."""
    if isinstance(value, dict):
        return {k: _without_cache_markers(v) for k, v in value.items() if k != "cache_control"}
    if isinstance(value, list):
        return [_without_cache_markers(v) for v in value]
    return value


def _call_kwargs(account: Account, api_key: str, payload: dict[str, Any], settings: Settings) -> dict[str, Any]:
    model = resolve_served_model(account, str(payload.get("model", "")))
    messages = payload.get("messages", [])
    if account.provider != "anthropic" or account.base_url_override:
        messages = _without_cache_markers(messages)
        payload = {**payload, "tools": _without_cache_markers(payload.get("tools"))}
    kwargs: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "api_key": api_key,
        "num_retries": 0,
        "timeout": settings.timeout_connect_s + settings.timeout_first_byte_s,
    }
    if account.base_url_override:
        kwargs["api_base"] = account.base_url_override
        kwargs["custom_llm_provider"] = "openai"
    for key in FORWARDED_PARAMS:
        if key in payload and payload[key] is not None:
            kwargs[key] = payload[key]
    kwargs["drop_params"] = True  # a parameter a provider lacks is dropped, not turned into an error
    return kwargs


BILLING_MARKERS = (
    "insufficient balance",
    "insufficient_quota",
    "insufficient funds",
    "credit balance is too low",
    "out of credits",
    "no resource package",
    "please recharge",
    "payment required",
    "billing_hard_limit",
    "exceeded your current quota",
)


def is_billing_error(exc: Exception) -> bool:
    """The account has no money or quota left (not a transient rate limit)."""
    if getattr(exc, "status_code", None) == 402:
        return True
    text = str(exc).lower()
    return any(marker in text for marker in BILLING_MARKERS)


def _classify(exc: Exception) -> UpstreamError:
    headers: dict[str, str] = {}
    resp_headers = getattr(exc, "headers", None)
    if isinstance(resp_headers, dict):
        headers = {str(k): str(v) for k, v in resp_headers.items()}
    name = type(exc).__name__
    if is_billing_error(exc):
        return UpstreamError("quota", headers)
    if isinstance(exc, litellm.exceptions.RateLimitError):
        return UpstreamError("rate_limit", headers)
    if isinstance(exc, (litellm.exceptions.Timeout, TimeoutError)):
        return UpstreamError("timeout", headers)
    if isinstance(exc, (litellm.exceptions.APIConnectionError, ConnectionError)):
        return UpstreamError("network", headers)
    if isinstance(exc, litellm.exceptions.AuthenticationError):
        return UpstreamError("auth", headers)
    status = getattr(exc, "status_code", None)
    if isinstance(status, int) and status >= 500:
        return UpstreamError("server_error", headers)
    return UpstreamError(f"error:{name}", headers)


def usage_from_response(response: Any) -> dict[str, int] | None:
    usage = getattr(response, "usage", None)
    if usage is None:
        return None
    prompt = int(getattr(usage, "prompt_tokens", 0) or 0)  # total input, cached tokens included
    completion = int(getattr(usage, "completion_tokens", 0) or 0)
    details = getattr(usage, "prompt_tokens_details", None)
    cache_read = int(getattr(details, "cached_tokens", 0) or 0) if details is not None else 0
    cache_write = int(getattr(usage, "cache_creation_input_tokens", 0) or 0)
    return {"tokens_in": prompt, "tokens_out": completion, "cache_read": cache_read, "cache_write": cache_write}


def estimate_tokens_in(messages: list[dict[str, Any]]) -> int:
    try:
        return int(litellm.token_counter(messages=messages))
    except Exception:  # noqa: BLE001 — estimator must never fail a request
        return sum(len(str(m.get("content", ""))) // 4 for m in messages)


def estimate_tokens_from_chars(chars: int) -> int:
    return max(1, chars // 4)


@dataclass
class StreamHandle:
    """A committed-or-not stream with idle/first-byte watchdog state."""

    account: Account
    served_model: str
    iterator: Any
    started_at: float = field(default_factory=time.monotonic)
    first_byte_at: float | None = None
    chars_out: int = 0
    usage: dict[str, int] | None = None


async def open_stream(account: Account, api_key: str, payload: dict[str, Any], settings: Settings) -> StreamHandle:
    """Start a streaming attempt. Raises UpstreamError before any chunk (failover trigger)."""
    if uses_chatgpt(account):
        from aiswap import chatgpt  # noqa: PLC0415

        iterator = await chatgpt.open_stream(api_key, payload, settings)
        return StreamHandle(account=account, served_model=resolve_served_model(account, ""), iterator=iterator)
    if uses_claude_cli(account):
        from aiswap import relay  # noqa: PLC0415

        iterator = await relay.open_stream(account, payload, settings)
        return StreamHandle(account=account, served_model=resolve_served_model(account, ""), iterator=iterator)
    kwargs = _call_kwargs(account, api_key, payload, settings)
    kwargs["stream"] = True
    kwargs["stream_options"] = {"include_usage": True}
    try:
        response = await litellm.acompletion(**kwargs)
    except Exception as exc:  # noqa: BLE001 — classified below
        raise _classify(exc) from exc
    return StreamHandle(account=account, served_model=kwargs["model"], iterator=response)


async def next_chunk(handle: StreamHandle, settings: Settings, now_mono: float | None = None) -> Any:
    """Await the next chunk enforcing first-byte and idle timeouts (FR-004)."""
    now = time.monotonic() if now_mono is None else now_mono
    if handle.first_byte_at is None:
        budget = settings.timeout_first_byte_s - (now - handle.started_at)
    else:
        budget = settings.timeout_idle_s
    budget = max(0.1, budget)
    import asyncio  # noqa: PLC0415

    try:
        chunk = await asyncio.wait_for(handle.iterator.__anext__(), timeout=budget)
    except StopAsyncIteration:
        return None  # natural end of stream — NOT an interruption
    except TimeoutError as exc:
        phase = "first_byte" if handle.first_byte_at is None else "idle"
        raise UpstreamError(phase, {}) from exc
    except UpstreamError:
        raise
    except Exception as exc:  # noqa: BLE001 — mid-stream connection death → partial path
        raise _classify(exc) from exc
    if handle.first_byte_at is None:
        handle.first_byte_at = time.monotonic()
    text = extract_text(chunk)
    if text:
        handle.chars_out += len(text)
    usage = getattr(chunk, "usage", None)
    if usage is not None and int(getattr(usage, "total_tokens", 0) or 0):
        handle.usage = usage_from_response(chunk)
    return chunk


def extract_text(chunk: Any) -> str:
    try:
        delta = chunk.choices[0].delta
    except (AttributeError, IndexError):
        return ""
    content = getattr(delta, "content", None)
    if isinstance(content, str) and content:
        return content
    parts = getattr(delta, "content_blocks", None)
    if parts:
        return "".join(getattr(p, "text", "") or "" for p in parts)
    return ""


async def complete_non_stream(
    account: Account, api_key: str, payload: dict[str, Any], settings: Settings
) -> tuple[Any, dict[str, int]]:
    """Non-streaming call; raises UpstreamError on failover-trigger failures.

    Returns (response, usage) where usage carries `_latency_ms` and `estimated` bookkeeping keys.
    """
    started = time.monotonic()
    if uses_chatgpt(account):
        from aiswap import chatgpt  # noqa: PLC0415

        response = await chatgpt.complete(api_key, payload, settings)
    elif uses_claude_cli(account):
        from aiswap import relay  # noqa: PLC0415

        response = await relay.complete(account, payload, settings)
    else:
        kwargs = _call_kwargs(account, api_key, payload, settings)
        try:
            response = await litellm.acompletion(**kwargs)
        except Exception as exc:  # noqa: BLE001 — classified below
            raise _classify(exc) from exc
    provider_usage = usage_from_response(response)
    if provider_usage is not None:
        usage = {**provider_usage, "estimated": False}
    else:
        usage = {
            "tokens_in": estimate_tokens_in(payload.get("messages", [])),
            "tokens_out": estimate_tokens_from_chars(len(response_text(response))),
            "cache_read": 0,
            "cache_write": 0,
            "estimated": True,
        }
    usage["_latency_ms"] = int((time.monotonic() - started) * 1000)
    return response, usage


def response_text(response: Any) -> str:
    try:
        content = response.choices[0].message.content
    except (AttributeError, IndexError):
        return ""
    return content if isinstance(content, str) else ""
