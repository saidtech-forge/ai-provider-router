"""Identical requests asked again within a few minutes get the earlier answer back, with no upstream call."""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

# Fields that only say how an answer is delivered or who asked; two requests differing here want the same answer.
NOT_PART_OF_THE_ANSWER = ("stream", "stream_options", "user")
MAX_ENTRIES = 256
MAX_BYTES = 1_000_000


@dataclass
class Answer:
    data: dict[str, Any]  # OpenAI-style completion; `model` is the model the caller asked for
    chunks: list[dict[str, Any]]  # OpenAI-style stream chunks in order, without the usage chunk
    usage: dict[str, int]
    estimated: bool
    account_id: int
    served_model: str
    latency_ms: int


def reuse_key(payload: dict[str, Any]) -> str | None:
    """What answer a request asks for. None when it must always be answered afresh: it offers tools (the
    answer then depends on what the tools did) or wants several completions."""
    if not payload.get("model") or payload.get("tools") or payload.get("n", 1) != 1:
        return None
    body = {key: value for key, value in payload.items() if key not in NOT_PART_OF_THE_ANSWER}
    encoded = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def completion_from_chunks(chunks: list[dict[str, Any]], model: str) -> dict[str, Any]:
    """The non-streaming shape of a streamed answer (text and reasoning only: tool calls are never reused)."""
    text, reasoning, signature, finish, created = "", "", "", "stop", int(time.time())
    for chunk in chunks:
        created = chunk.get("created") or created
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or {}
            text += delta.get("content") or ""
            reasoning += delta.get("reasoning_content") or ""
            signature = delta.get("reasoning_signature") or signature
            finish = choice.get("finish_reason") or finish
    message: dict[str, Any] = {"role": "assistant", "content": text}
    if reasoning:
        message["reasoning_content"] = reasoning
    if signature:
        message["reasoning_signature"] = signature
    return {
        "id": f"chatcmpl-{uuid.uuid4().hex}",
        "object": "chat.completion",
        "created": created,
        "model": model,
        "choices": [{"index": 0, "message": message, "finish_reason": finish}],
    }


def chunks_from_completion(data: dict[str, Any]) -> list[dict[str, Any]]:
    """The stream a non-streamed answer replays as: its text, then the finish reason."""
    choice = (data.get("choices") or [{}])[0]
    message = choice.get("message") or {}
    delta: dict[str, Any] = {"content": message.get("content") or ""}
    if message.get("reasoning_content"):
        delta["reasoning_content"] = message["reasoning_content"]
    if message.get("reasoning_signature"):
        delta["reasoning_signature"] = message["reasoning_signature"]
    return [
        {"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
        {"choices": [{"index": 0, "delta": {}, "finish_reason": choice.get("finish_reason") or "stop"}]},
    ]


def chunk_to_dict(chunk: Any) -> dict[str, Any]:
    """A streamed chunk as plain JSON, whatever object the provider layer yielded."""
    if hasattr(chunk, "model_dump"):
        return dict(chunk.model_dump())
    return dict(vars(chunk))


class _Obj(SimpleNamespace):
    """Attribute access over stored JSON, for the stream adapters, which read provider chunk objects."""


def replay(value: Any) -> Any:
    if isinstance(value, dict):
        return _Obj(**{key: replay(item) for key, item in value.items()})
    if isinstance(value, list):
        return [replay(item) for item in value]
    return value


class AnswerCache:
    """This gateway process's memory only: bounded, and every entry expires on its own."""

    def __init__(self) -> None:
        self._entries: OrderedDict[str, tuple[float, Answer]] = OrderedDict()  # key → (expires at, monotonic)

    def get(self, key: str) -> Answer | None:
        item = self._entries.get(key)
        if item is None:
            return None
        expires, answer = item
        if time.monotonic() >= expires:
            del self._entries[key]
            return None
        self._entries.move_to_end(key)
        return answer

    def put(self, key: str, answer: Answer, ttl_s: int) -> None:
        if ttl_s <= 0:
            return
        size = len((answer.data.get("choices") or [{}])[0].get("message", {}).get("content") or "") + sum(
            len(json.dumps(chunk, ensure_ascii=False)) for chunk in answer.chunks
        )
        if size > MAX_BYTES:
            return
        self._entries[key] = (time.monotonic() + ttl_s, answer)
        self._entries.move_to_end(key)
        while len(self._entries) > MAX_ENTRIES:
            self._entries.popitem(last=False)

    def forget_account(self, account_id: int) -> None:
        """Answers of an account that was removed must not be handed out under its name again."""
        for key in [key for key, (_stored, answer) in self._entries.items() if answer.account_id == account_id]:
            del self._entries[key]

    def __len__(self) -> int:
        return len(self._entries)
