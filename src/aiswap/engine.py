"""Provider calls via LiteLLM's completion layer with our own timeouts and usage handling (R1)."""

from __future__ import annotations

import contextlib
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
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


def uses_codex_cli(account: Account) -> bool:
    return account.kind == "oauth_subscription" and account.provider == "codex"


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


def _with_long_cache(value: Any) -> Any:
    """Ask for an hour-long prompt cache where the app only asked for Anthropic's default five minutes."""
    if isinstance(value, dict):
        marker = value.get("cache_control")
        out = {k: _with_long_cache(v) for k, v in value.items()}
        if isinstance(marker, dict) and marker.get("type") == "ephemeral" and not marker.get("ttl"):
            out["cache_control"] = {**marker, "ttl": "1h"}
        return out
    if isinstance(value, list):
        return [_with_long_cache(v) for v in value]
    return value


LONG_CACHE_REFUSED = False  # the provider turned the hour-long marker down: no request carries it again


def wants_long_cache(account: Account, settings: Settings) -> bool:
    """Only a native Anthropic key speaks `cache_control`; a custom endpoint on the same provider does not."""
    native = account.provider == "anthropic" and not account.base_url_override
    return native and settings.cache_ttl_1h and not LONG_CACHE_REFUSED


def _call_kwargs(
    account: Account, api_key: str, payload: dict[str, Any], settings: Settings, *, stream: bool = False
) -> dict[str, Any]:
    model = resolve_served_model(account, str(payload.get("model", "")))
    messages = payload.get("messages", [])
    native_anthropic = account.provider == "anthropic" and not account.base_url_override
    if wants_long_cache(account, settings):
        messages, tools = _with_long_cache(messages), _with_long_cache(payload.get("tools"))
    elif native_anthropic:
        tools = payload.get("tools")  # the app's own markers stand: the five-minute cache
    else:
        messages, tools = _without_cache_markers(messages), _without_cache_markers(payload.get("tools"))
    payload = {**payload, "tools": tools}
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
    if stream:
        kwargs["stream"] = True
        kwargs["stream_options"] = {"include_usage": True}
        # The HTTP read timeout is the time between two pieces of the answer: it must outlast the idle
        # watchdog, or a model quietly writing a large tool call would be cut by the HTTP client first.
        kwargs["timeout"] = httpx.Timeout(
            settings.timeout_connect_s, read=settings.timeout_idle_s + KEEPALIVE_S, write=30.0, pool=30.0
        )
    return kwargs


def _refused_long_cache(exc: Exception) -> bool:
    """The provider turned down the hour-long cache marker itself (a 400 that speaks of it), nothing else."""
    text = str(exc).lower()
    return getattr(exc, "status_code", None) == 400 and ("ttl" in text or "cache_control" in text)


async def _acompletion(
    account: Account, api_key: str, payload: dict[str, Any], settings: Settings, *, stream: bool
) -> Any:
    """One LiteLLM call. A refused hour-long marker is dropped for good and the call is made once more,
    so a marker the provider does not know can never make an account unusable."""
    global LONG_CACHE_REFUSED  # noqa: PLW0603
    asked_long = wants_long_cache(account, settings)
    try:
        return await litellm.acompletion(**_call_kwargs(account, api_key, payload, settings, stream=stream))
    except Exception as exc:  # noqa: BLE001 — classified below
        if not (asked_long and _refused_long_cache(exc)):
            raise _classify(exc) from exc
    LONG_CACHE_REFUSED = True
    return await litellm.acompletion(**_call_kwargs(account, api_key, payload, settings, stream=stream))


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
    # Anthropic bills an hour-long cache write at twice the input price, a five-minute one at 1.25x.
    split = getattr(details, "cache_creation_token_details", None) if details is not None else None
    write_1h = int(getattr(split, "ephemeral_1h_input_tokens", 0) or 0) if split is not None else 0
    return {
        "tokens_in": prompt,
        "tokens_out": completion,
        "cache_read": cache_read,
        "cache_write": cache_write,
        "cache_write_1h": min(write_1h, cache_write),
    }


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
    last_chunk_at: float | None = None
    pending: Any = None  # the __anext__() call being waited for; it keeps running while we send keep-alives
    deadline: float = 0.0  # monotonic time at which the current wait gives up


KEEPALIVE = object()  # returned by next_chunk when the upstream is quiet but its time is not up yet
KEEPALIVE_S = 15.0


async def open_stream(
    account: Account, api_key: str, payload: dict[str, Any], settings: Settings, memory_block: str = ""
) -> StreamHandle:
    """Start a streaming attempt. Raises UpstreamError before any chunk (failover trigger)."""
    if uses_chatgpt(account):
        from aiswap import chatgpt  # noqa: PLC0415

        iterator = await chatgpt.open_stream(api_key, payload, settings)
        return StreamHandle(account=account, served_model=resolve_served_model(account, ""), iterator=iterator)
    if uses_claude_cli(account):
        from aiswap import relay  # noqa: PLC0415

        iterator = await relay.open_stream(account, payload, settings, memory_block)
        return StreamHandle(account=account, served_model=resolve_served_model(account, ""), iterator=iterator)
    if uses_codex_cli(account):
        from aiswap import codex_relay  # noqa: PLC0415

        iterator = await codex_relay.open_stream(account, payload, settings, memory_block)
        return StreamHandle(account=account, served_model=resolve_served_model(account, ""), iterator=iterator)
    response = await _acompletion(account, api_key, payload, settings, stream=True)
    served = resolve_served_model(account, str(payload.get("model", "")))
    return StreamHandle(account=account, served_model=served, iterator=response)


async def abort_stream(handle: StreamHandle) -> None:
    """Give up on a stream whose upstream stopped answering: stop waiting for it and close it."""
    import asyncio  # noqa: PLC0415

    if handle.pending is not None:
        handle.pending.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await handle.pending
        handle.pending = None
    close = getattr(handle.iterator, "aclose", None)
    if close is not None:
        with contextlib.suppress(Exception):
            await close()


async def next_chunk(handle: StreamHandle, settings: Settings, now_mono: float | None = None) -> Any:
    """Await the next chunk enforcing first-byte and idle timeouts (FR-004).

    A model can be silent for minutes while it writes a large tool call, so while the upstream is quiet
    but its time is not up this returns KEEPALIVE every few seconds instead of a chunk; the caller passes
    a keep-alive on to its own client. The wait itself is never cut and restarted: that would break the
    upstream iterator.
    """
    import asyncio  # noqa: PLC0415

    now = time.monotonic() if now_mono is None else now_mono
    if handle.first_byte_at is None:
        budget, anchor, phase = settings.timeout_first_byte_s, handle.started_at, "first_byte"
    else:
        budget, anchor, phase = settings.timeout_idle_s, handle.last_chunk_at or now, "idle"
    slice_s = max(0.05, min(KEEPALIVE_S, budget / 3))
    if handle.pending is None:
        handle.pending = asyncio.ensure_future(handle.iterator.__anext__())
        handle.deadline = max(now + 0.1, anchor + budget)  # fixed for this wait: a keep-alive never pushes it out
    left = handle.deadline - time.monotonic()
    if left <= 0:
        await abort_stream(handle)
        raise UpstreamError(phase, {})
    done, _ = await asyncio.wait({handle.pending}, timeout=min(left, slice_s))
    if not done:
        return KEEPALIVE
    task, handle.pending = handle.pending, None
    try:
        chunk = task.result()
    except StopAsyncIteration:
        return None  # natural end of stream — NOT an interruption
    except UpstreamError:
        raise
    except Exception as exc:  # noqa: BLE001 — mid-stream connection death → partial path
        raise _classify(exc) from exc
    handle.last_chunk_at = time.monotonic()
    if handle.first_byte_at is None:
        handle.first_byte_at = handle.last_chunk_at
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
    account: Account,
    api_key: str,
    payload: dict[str, Any],
    settings: Settings,
    memory_block: str = "",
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

        response = await relay.complete(account, payload, settings, memory_block)
    elif uses_codex_cli(account):
        from aiswap import codex_relay  # noqa: PLC0415

        response = await codex_relay.complete(account, payload, settings, memory_block)
    else:
        served = {**payload}
        if memory_block:  # the block rides only on API-key paths; relay shapes inject it themselves
            from aiswap import memory as memory_mod  # noqa: PLC0415

            memory_mod.append_to_system(served, memory_block)
        response = await _acompletion(account, api_key, served, settings, stream=False)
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
