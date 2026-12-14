"""Context optimizer: clear old tool results and stale thinking before a request leaves.

Mirrors Anthropic's server-side context-editing semantics (beta context-management-2025-06-27)
for every provider: when the estimated input passes a trigger, tool results older than the
kept window become placeholders (content only — tool_call/tool_result id pairing is never
touched), and only when at least `clear_at_least` tokens would be freed, so a clear is worth
the cache miss it causes.

A request that matches a live relay session never reaches this module: the relays match
conversations by message fingerprints, and rewriting history would break swap continuity.
"""

from __future__ import annotations

from typing import Any

from aiswap import engine

CLEAR_NOTE = "[cleared: older tool result removed to save context]"
THINKING_NOTE = "[cleared: older reasoning removed to save context]"


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            part.get("text", "") for part in content if isinstance(part, dict) and part.get("type") == "text"
        )
    return ""


def _tail_index(messages: list[dict[str, Any]]) -> int:
    """Messages after the last assistant message belong to the turn in progress: never cleared."""
    for index in range(len(messages) - 1, -1, -1):
        if messages[index].get("role") == "assistant":
            return index + 1
    return 0


def _clear_tool_results(payload: dict[str, Any], keep: int, start: int) -> tuple[int, list[tuple[dict[str, Any], Any]]]:
    """Which older tool results would be cleared and the token estimate freed; nothing mutated yet."""
    candidates: list[tuple[dict[str, Any], Any]] = []
    freed = 0
    kept = 0
    for index in range(start - 1, -1, -1):  # everything before the turn in progress, newest first
        message = payload["messages"][index]
        if message.get("role") != "tool":
            continue
        if kept < keep:  # the most recent results, newest first, stay
            kept += 1
            continue
        content = message.get("content")
        before = len(_text(content))
        if before == 0 or content == CLEAR_NOTE:
            continue
        candidates.append((message, content))
        freed += before // 4
    return freed, candidates


def _clear_thinking(payload: dict[str, Any], keep: int, start: int) -> tuple[int, list[tuple[dict[str, Any], Any]]]:
    """Which older assistant reasoning would be cleared; nothing mutated yet."""
    candidates: list[tuple[dict[str, Any], Any]] = []
    freed = 0
    kept = 0
    for index in range(start - 1, -1, -1):  # completed turns only; the turn in progress keeps its thinking
        message = payload["messages"][index]
        if message.get("role") != "assistant":
            continue
        thinking = message.get("reasoning_content")
        if not thinking:
            continue
        if kept < keep:
            kept += 1
            continue
        candidates.append((message, thinking))
        freed += len(str(thinking)) // 4
    return freed, candidates


def optimize_payload(
    payload: dict[str, Any],
    *,
    enabled: bool,
    trigger_input_tokens: int,
    keep_tool_uses: int,
    keep_thinking_turns: int,
    clear_at_least_tokens: int,
) -> dict[str, Any]:
    """The payload, possibly rewritten. Measure first: clear only when the freed tokens are
    worth the cache invalidation the clear causes (Anthropic's clear_at_least rationale)."""
    if not enabled:
        return payload
    messages = payload.get("messages") or []
    if not messages:
        return payload
    estimated = engine.estimate_tokens_in(messages)
    if estimated <= trigger_input_tokens:
        return payload
    start = _tail_index(messages)
    freed, tool_candidates = _clear_tool_results(payload, keep_tool_uses, start)
    thinking_freed, thinking_candidates = _clear_thinking(payload, keep_thinking_turns, start)
    total = freed + thinking_freed
    if total < clear_at_least_tokens:
        return payload  # not worth the cache miss; history stays exactly as the caller sent it
    for message, _original in tool_candidates:
        message["content"] = CLEAR_NOTE
    for message, _original in thinking_candidates:
        message["reasoning_content"] = THINKING_NOTE
    if total:
        payload["optimizer_cleared_tokens"] = total
    return payload
