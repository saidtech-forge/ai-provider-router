"""OpenAI ⇄ Anthropic payload and stream translation (research R2, contracts)."""

from __future__ import annotations

import json
import time
import uuid
from typing import Any

STOP_REASON_MAP = {"tool_calls": "tool_use", "length": "max_tokens", "stop": "end_turn"}


def anthropic_request_to_payload(body: dict[str, Any]) -> dict[str, Any]:
    """Anthropic /v1/messages body → internal OpenAI-style payload."""
    messages: list[dict[str, Any]] = []
    system = body.get("system")
    if system:
        text = system if isinstance(system, str) else "".join(b.get("text", "") for b in system)
        messages.append({"role": "system", "content": text})
    for message in body.get("messages", []):
        content = message.get("content")
        if isinstance(content, list):
            content = "".join(
                block.get("text", "") for block in content if block.get("type") == "text"
            )
        messages.append({"role": message.get("role", "user"), "content": content})
    payload: dict[str, Any] = {
        "model": str(body.get("model", "")),
        "messages": messages,
        "max_tokens": body.get("max_tokens", 1024),
    }
    if body.get("temperature") is not None:
        payload["temperature"] = body["temperature"]
    return payload


def response_to_anthropic_message(
    response: Any, requested_model: str, usage: dict[str, int]
) -> dict[str, Any]:
    text = ""
    try:
        content = response.choices[0].message.content
        if isinstance(content, str):
            text = content
    except (AttributeError, IndexError):
        text = ""
    raw_stop = None
    try:
        raw_stop = response.choices[0].finish_reason
    except (AttributeError, IndexError):
        raw_stop = None
    return {
        "id": f"msg_{uuid.uuid4().hex}",
        "type": "message",
        "role": "assistant",
        "model": requested_model,
        "content": [{"type": "text", "text": text}],
        "stop_reason": STOP_REASON_MAP.get(str(raw_stop), "end_turn"),
        "stop_sequence": None,
        "usage": {
            "input_tokens": usage.get("tokens_in", 0),
            "output_tokens": usage.get("tokens_out", 0),
            "cache_read_input_tokens": usage.get("cache_read", 0),
            "cache_creation_input_tokens": usage.get("cache_write", 0),
        },
    }


def _sse(event: object, data: dict[str, Any]) -> str:
    prefix = f"event: {event}\n" if event else ""
    return f"{prefix}data: {json.dumps(data, ensure_ascii=False)}\n\n"


class OpenAIStreamAdapter:
    protocol = "openai"

    def __init__(self, requested_model: str) -> None:
        self.model = requested_model

    def first_events(self) -> list[str]:
        chunk = {
            "id": f"chatcmpl-{uuid.uuid4().hex}",
            "object": "chat.completion.chunk",
            "created": int(time.time()),
            "model": self.model,
            "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}],
        }
        return [_sse(None, chunk)]

    def delta_events(self, text: str) -> list[str]:
        chunk = {
            "id": f"chatcmpl-{uuid.uuid4().hex}",
            "object": "chat.completion.chunk",
            "created": int(time.time()),
            "model": self.model,
            "choices": [{"index": 0, "delta": {"content": text}, "finish_reason": None}],
        }
        return [_sse(None, chunk)]

    def final_events(self, usage: dict[str, int] | None, estimated: bool) -> list[str]:
        lines: list[str] = []
        if usage is not None:
            usage_body = {
                "id": f"chatcmpl-{uuid.uuid4().hex}",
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

    def extract_delta_text(self, chunk: Any) -> str:
        try:
            delta = chunk.choices[0].delta
        except (AttributeError, IndexError):
            return ""
        content = getattr(delta, "content", None)
        return content if isinstance(content, str) and content else ""


class AnthropicStreamAdapter:
    protocol = "anthropic"

    def __init__(self, requested_model: str) -> None:
        self.model = requested_model
        self.message_id = f"msg_{uuid.uuid4().hex}"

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
        block_start = {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "text", "text": ""},
        }
        return [_sse(start["type"], start), _sse(block_start["type"], block_start)]

    def delta_events(self, text: str) -> list[str]:
        delta = {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}}
        return [_sse(delta["type"], delta)]

    def final_events(self, usage: dict[str, int] | None, estimated: bool) -> list[str]:
        del estimated
        block_stop = {"type": "content_block_stop", "index": 0}
        message_delta = {
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn", "stop_sequence": None},
            "usage": {
                "input_tokens": (usage or {}).get("tokens_in", 0),
                "output_tokens": (usage or {}).get("tokens_out", 0),
            },
        }
        message_stop = {"type": "message_stop"}
        return [
            _sse(block_stop["type"], block_stop),
            _sse(message_delta["type"], message_delta),
            _sse(message_stop["type"], message_stop),
        ]

    def terminal_error_events(self, reason: str) -> list[str]:
        body = {
            "type": "error",
            "error": {"type": "overloaded_error", "message": f"aiswap: upstream stream interrupted ({reason})"},
        }
        return [_sse("error", body)]

    def extract_delta_text(self, chunk: Any) -> str:
        try:
            delta = chunk.choices[0].delta
        except (AttributeError, IndexError):
            return ""
        content = getattr(delta, "content", None)
        return content if isinstance(content, str) and content else ""


def adapter_for(protocol: str, requested_model: str) -> OpenAIStreamAdapter | AnthropicStreamAdapter:
    if protocol == "anthropic":
        return AnthropicStreamAdapter(requested_model)
    return OpenAIStreamAdapter(requested_model)
