"""OpenAI ⇄ Anthropic payload and stream translation (research R2, contracts).

Internally everything is an OpenAI-style chat payload. Tool calls are first-class: coding agents
are driven by them, so requests keep `tools` / `tool_use` / `tool_result`, responses keep
`tool_calls`, and streams forward arguments as they arrive with the right stop reason.
"""

from __future__ import annotations

import json
import time
import uuid
from typing import Any

STOP_REASON_MAP = {"tool_calls": "tool_use", "function_call": "tool_use", "length": "max_tokens", "stop": "end_turn"}


def _text_of(blocks: Any) -> str:
    if isinstance(blocks, str):
        return blocks
    if not isinstance(blocks, list):
        return ""
    return "".join(b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text")


def _image_url(block: dict[str, Any]) -> str | None:
    source = block.get("source") or {}
    if source.get("type") == "base64":
        return f"data:{source.get('media_type', 'image/png')};base64,{source.get('data', '')}"
    if source.get("type") == "url":
        return str(source.get("url", "")) or None
    return None


def _tool_result_text(block: dict[str, Any]) -> str:
    text = _text_of(block.get("content", ""))
    return f"[error] {text}" if block.get("is_error") else text


def _cached(part: dict[str, Any], block: dict[str, Any]) -> dict[str, Any]:
    """Keep the client's prompt-cache marker (Claude Code sets them) so an Anthropic key gets cache hits."""
    if isinstance(block.get("cache_control"), dict):
        return {**part, "cache_control": block["cache_control"]}
    return part


def _convert_message(message: dict[str, Any]) -> list[dict[str, Any]]:
    role = message.get("role", "user")
    content = message.get("content")
    if isinstance(content, str) or content is None:
        return [{"role": role, "content": content or ""}]
    parts: list[dict[str, Any]] = []
    tool_calls: list[dict[str, Any]] = []
    tool_results: list[dict[str, Any]] = []
    for block in content:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "text":
            parts.append(_cached({"type": "text", "text": block.get("text", "")}, block))
        elif kind == "image":
            url = _image_url(block)
            if url:
                parts.append(_cached({"type": "image_url", "image_url": {"url": url}}, block))
        elif kind == "tool_use":
            tool_calls.append(
                {
                    "id": block.get("id", ""),
                    "type": "function",
                    "function": {"name": block.get("name", ""), "arguments": json.dumps(block.get("input") or {})},
                }
            )
        elif kind == "tool_result":
            tool_results.append(block)
    keep_list = any(p["type"] == "image_url" or "cache_control" in p for p in parts)
    body: str | list[dict[str, Any]] = parts if keep_list else "".join(p["text"] for p in parts)
    if role == "assistant":
        assistant: dict[str, Any] = {"role": "assistant", "content": body or None}
        if tool_calls:
            assistant["tool_calls"] = tool_calls
        return [assistant]
    converted: list[dict[str, Any]] = []
    for result in tool_results:
        result_text = _tool_result_text(result)
        content_out: str | list[dict[str, Any]] = result_text
        if isinstance(result.get("cache_control"), dict):
            content_out = [_cached({"type": "text", "text": result_text}, result)]
        converted.append({"role": "tool", "tool_call_id": result.get("tool_use_id", ""), "content": content_out})
    if body:
        converted.append({"role": "user", "content": body})
    return converted


def _convert_tools(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        _cached(
            {
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "description": tool.get("description", ""),
                    "parameters": tool["input_schema"],
                },
            },
            tool,
        )
        for tool in tools
        if isinstance(tool, dict) and tool.get("name") and "input_schema" in tool
    ]


THINKING_BUDGET_EFFORT = ((4_000, "low"), (16_000, "medium"), (48_000, "high"))


def _effort(body: dict[str, Any]) -> str | None:
    """Anthropic `output_config.effort`, or a `thinking` budget, as an OpenAI-style reasoning_effort."""
    configured = (body.get("output_config") or {}).get("effort")
    if configured:
        return str(configured)
    thinking = body.get("thinking") or {}
    if thinking.get("type") == "enabled" and isinstance(thinking.get("budget_tokens"), int):
        budget = thinking["budget_tokens"]
        return next((level for limit, level in THINKING_BUDGET_EFFORT if budget <= limit), "max")
    return None


def anthropic_request_to_payload(body: dict[str, Any]) -> dict[str, Any]:
    """Anthropic /v1/messages body → internal OpenAI-style payload."""
    messages: list[dict[str, Any]] = []
    system = body.get("system")
    if system:
        blocks = (
            [b for b in system if isinstance(b, dict) and b.get("type") == "text"] if isinstance(system, list) else []
        )
        if any("cache_control" in b for b in blocks):
            messages.append(
                {"role": "system", "content": [_cached({"type": "text", "text": b.get("text", "")}, b) for b in blocks]}
            )
        else:
            text = system if isinstance(system, str) else "\n\n".join(b.get("text", "") for b in blocks)
            if text:
                messages.append({"role": "system", "content": text})
    for message in body.get("messages", []):
        messages.extend(_convert_message(message))
    payload: dict[str, Any] = {
        "model": str(body.get("model", "")),
        "messages": messages,
        "max_tokens": body.get("max_tokens", 1024),
    }
    for key in ("temperature", "top_p"):
        if body.get(key) is not None:
            payload[key] = body[key]
    if body.get("stop_sequences"):
        payload["stop"] = body["stop_sequences"]
    level = _effort(body)
    if level:
        payload["reasoning_effort"] = level
    tools = _convert_tools(body.get("tools") or [])
    if tools:
        payload["tools"] = tools
        choice = body.get("tool_choice") or {}
        kind = choice.get("type")
        if kind == "any":
            payload["tool_choice"] = "required"
        elif kind == "none":
            payload["tool_choice"] = "none"
        elif kind == "tool" and choice.get("name"):
            payload["tool_choice"] = {"type": "function", "function": {"name": choice["name"]}}
        elif kind == "auto":
            payload["tool_choice"] = "auto"
        if choice.get("disable_parallel_tool_use"):
            payload["parallel_tool_calls"] = False
    return payload


def _tool_input(arguments: Any) -> dict[str, Any]:
    try:
        parsed = json.loads(arguments) if isinstance(arguments, str) and arguments else {}
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def response_to_anthropic_message(response: Any, requested_model: str, usage: dict[str, int]) -> dict[str, Any]:
    blocks: list[dict[str, Any]] = []
    raw_stop: Any = None
    try:
        choice = response.choices[0]
        raw_stop = choice.finish_reason
        thinking = getattr(choice.message, "reasoning_content", None)
        if isinstance(thinking, str) and thinking:
            signature = getattr(choice.message, "reasoning_signature", None) or ""
            blocks.append({"type": "thinking", "thinking": thinking, "signature": signature})
        content = choice.message.content
        if isinstance(content, str) and content:
            blocks.append({"type": "text", "text": content})
        for call in getattr(choice.message, "tool_calls", None) or []:
            blocks.append(
                {
                    "type": "tool_use",
                    "id": call.id or f"toolu_{uuid.uuid4().hex[:24]}",
                    "name": call.function.name,
                    "input": _tool_input(call.function.arguments),
                }
            )
    except (AttributeError, IndexError):
        pass
    if not blocks:
        blocks.append({"type": "text", "text": ""})
    return {
        "id": f"msg_{uuid.uuid4().hex}",
        "type": "message",
        "role": "assistant",
        "model": requested_model,
        "content": blocks,
        "stop_reason": STOP_REASON_MAP.get(str(raw_stop), "end_turn"),
        "stop_sequence": None,
        "usage": anthropic_usage(usage),
    }


def anthropic_usage(usage: dict[str, int] | None) -> dict[str, int]:
    """Anthropic counts input without the cached part; the ledger's tokens_in includes it."""
    usage = usage or {}
    read, write = usage.get("cache_read", 0), usage.get("cache_write", 0)
    return {
        "input_tokens": max(0, usage.get("tokens_in", 0) - read - write),
        "output_tokens": usage.get("tokens_out", 0),
        "cache_read_input_tokens": read,
        "cache_creation_input_tokens": write,
    }


def _sse(event: object, data: dict[str, Any]) -> str:
    prefix = f"event: {event}\n" if event else ""
    return f"{prefix}data: {json.dumps(data, ensure_ascii=False)}\n\n"


SSE_KEEPALIVE = ": keep-alive\n\n"  # an SSE comment: every client skips it, none times out while the model is quiet


def choice_finish(chunk: Any) -> str | None:
    """The finish reason a chunk carries, if any (None for deltas and usage-only chunks)."""
    try:
        return chunk.choices[0].finish_reason or None
    except (AttributeError, IndexError):
        return None


def _choice_delta(chunk: Any) -> tuple[Any, str | None]:
    """(delta, finish_reason) of the first choice, or (None, None) for usage-only chunks."""
    try:
        choice = chunk.choices[0]
    except (AttributeError, IndexError):
        return None, None
    return getattr(choice, "delta", None), getattr(choice, "finish_reason", None)


def _delta_tool_calls(delta: Any) -> list[Any]:
    return list(getattr(delta, "tool_calls", None) or [])


class OpenAIStreamAdapter:
    protocol = "openai"

    def __init__(self, requested_model: str) -> None:
        self.model = requested_model
        self.stream_id = f"chatcmpl-{uuid.uuid4().hex}"

    def _chunk(self, delta: dict[str, Any], finish: str | None = None) -> str:
        return _sse(
            None,
            {
                "id": self.stream_id,
                "object": "chat.completion.chunk",
                "created": int(time.time()),
                "model": self.model,
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
            },
        )

    def first_events(self) -> list[str]:
        return [self._chunk({"role": "assistant", "content": ""})]

    def feed(self, chunk: Any) -> list[str]:
        """Forward text, reasoning, tool-call deltas and the finish reason of one upstream chunk."""
        delta, finish = _choice_delta(chunk)
        if delta is None:
            return []
        out: dict[str, Any] = {}
        content = getattr(delta, "content", None)
        if isinstance(content, str) and content:
            out["content"] = content
        reasoning = getattr(delta, "reasoning_content", None)
        if isinstance(reasoning, str) and reasoning:
            out["reasoning_content"] = reasoning
        calls = []
        for position, call in enumerate(_delta_tool_calls(delta)):
            function = getattr(call, "function", None)
            item: dict[str, Any] = {"index": getattr(call, "index", None) or position, "type": "function"}
            if getattr(call, "id", None):
                item["id"] = call.id
            fn: dict[str, Any] = {}
            if function is not None and getattr(function, "name", None):
                fn["name"] = function.name
            if function is not None and getattr(function, "arguments", None) is not None:
                fn["arguments"] = function.arguments
            item["function"] = fn
            calls.append(item)
        if calls:
            out["tool_calls"] = calls
        if not out and not finish:
            return []
        return [self._chunk(out, finish)]

    def final_events(self, usage: dict[str, int] | None, estimated: bool) -> list[str]:
        lines: list[str] = []
        if usage is not None:
            usage_body = {
                "id": self.stream_id,
                "object": "chat.completion.chunk",
                "created": int(time.time()),
                "model": self.model,
                "choices": [],
                "usage": {
                    "prompt_tokens": usage.get("tokens_in", 0),
                    "completion_tokens": usage.get("tokens_out", 0),
                    "total_tokens": usage.get("tokens_in", 0) + usage.get("tokens_out", 0),
                    "aiswap_estimated": estimated,
                },
            }
            lines.append(_sse(None, usage_body))
        lines.append("data: [DONE]\n\n")
        return lines

    def terminal_error_events(self, reason: str) -> list[str]:
        body = {
            "error": {
                "message": f"aiswap: upstream stream interrupted ({reason})",
                "type": "aiswap_upstream_failure",
                "param": None,
                "code": "aiswap_stream_interrupted",
            }
        }
        return [_sse(None, body), "data: [DONE]\n\n"]


class AnthropicStreamAdapter:
    protocol = "anthropic"

    def __init__(self, requested_model: str) -> None:
        self.model = requested_model
        self.message_id = f"msg_{uuid.uuid4().hex}"
        self._index = -1
        self._open: str | None = None  # "text" | "tool" | None
        self._tool_blocks: dict[int, int] = {}
        self._finish: str | None = None

    def first_events(self) -> list[str]:
        start = {
            "type": "message_start",
            "message": {
                "id": self.message_id,
                "type": "message",
                "role": "assistant",
                "model": self.model,
                "content": [],
                "stop_reason": None,
                "usage": {"input_tokens": 0, "output_tokens": 0},
            },
        }
        return [_sse(start["type"], start)]

    def _close(self) -> list[str]:
        if self._open is None:
            return []
        self._open = None
        return [_sse("content_block_stop", {"type": "content_block_stop", "index": self._index})]

    def _start(self, kind: str, block: dict[str, Any]) -> list[str]:
        events = self._close()
        self._index += 1
        self._open = kind
        events.append(
            _sse("content_block_start", {"type": "content_block_start", "index": self._index, "content_block": block})
        )
        return events

    def _delta(self, delta: dict[str, Any]) -> str:
        return _sse("content_block_delta", {"type": "content_block_delta", "index": self._index, "delta": delta})

    def feed(self, chunk: Any) -> list[str]:
        delta, finish = _choice_delta(chunk)
        if delta is None:
            return []
        events: list[str] = []
        thinking = getattr(delta, "reasoning_content", None)
        if isinstance(thinking, str) and thinking:
            if self._open != "thinking":
                events += self._start("thinking", {"type": "thinking", "thinking": ""})
            events.append(self._delta({"type": "thinking_delta", "thinking": thinking}))
        signature = getattr(delta, "reasoning_signature", None)
        if isinstance(signature, str) and signature and self._open == "thinking":
            events.append(self._delta({"type": "signature_delta", "signature": signature}))
        text = getattr(delta, "content", None)
        if isinstance(text, str) and text:
            if self._open != "text":
                events += self._start("text", {"type": "text", "text": ""})
            events.append(
                _sse(
                    "content_block_delta",
                    {
                        "type": "content_block_delta",
                        "index": self._index,
                        "delta": {"type": "text_delta", "text": text},
                    },
                )
            )
        for position, call in enumerate(_delta_tool_calls(delta)):
            source = getattr(call, "index", None) or position
            function = getattr(call, "function", None)
            if source not in self._tool_blocks:
                events += self._start(
                    "tool",
                    {
                        "type": "tool_use",
                        "id": getattr(call, "id", None) or f"toolu_{uuid.uuid4().hex[:24]}",
                        "name": getattr(function, "name", None) or "",
                        "input": {},
                    },
                )
                self._tool_blocks[source] = self._index
            arguments = getattr(function, "arguments", None)
            if arguments:
                events.append(
                    _sse(
                        "content_block_delta",
                        {
                            "type": "content_block_delta",
                            "index": self._tool_blocks[source],
                            "delta": {"type": "input_json_delta", "partial_json": arguments},
                        },
                    )
                )
        if finish:
            self._finish = finish
        return events

    def final_events(self, usage: dict[str, int] | None, estimated: bool) -> list[str]:
        del estimated
        events = self._close()
        if self._index < 0:  # nothing was produced: a valid message still needs one block
            events = self._start("text", {"type": "text", "text": ""}) + self._close()
        message_delta = {
            "type": "message_delta",
            "delta": {"stop_reason": STOP_REASON_MAP.get(str(self._finish), "end_turn"), "stop_sequence": None},
            "usage": anthropic_usage(usage),
        }
        events.append(_sse("message_delta", message_delta))
        events.append(_sse("message_stop", {"type": "message_stop"}))
        return events

    def terminal_error_events(self, reason: str) -> list[str]:
        body = {
            "type": "error",
            "error": {"type": "overloaded_error", "message": f"aiswap: upstream stream interrupted ({reason})"},
        }
        return [_sse("error", body)]


def adapter_for(protocol: str, requested_model: str) -> OpenAIStreamAdapter | AnthropicStreamAdapter:
    if protocol == "anthropic":
        return AnthropicStreamAdapter(requested_model)
    return OpenAIStreamAdapter(requested_model)
