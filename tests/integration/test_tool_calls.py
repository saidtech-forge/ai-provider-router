"""Tool calls survive the gateway in both protocols, streaming and not.

Coding agents (Claude Code, opencode, Cline) are driven by tool calls, so text-only fidelity
is not enough: arguments arrive in pieces, text can precede the call, and the stop reason must
say a tool was requested.
"""

from __future__ import annotations

import json
from typing import Any

from tests.conftest import seed_account

from aiswap.proxy.translate import anthropic_request_to_payload, response_to_anthropic_message

TOOLS = [
    {
        "name": "get_weather",
        "description": "Weather for a city",
        "input_schema": {"type": "object", "properties": {"city": {"type": "string"}}},
    }
]


def _sse_json(text: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    event = ""
    for line in text.splitlines():
        if line.startswith("event: "):
            event = line[7:]
        elif line.startswith("data: ") and line != "data: [DONE]":
            events.append((event, json.loads(line[6:])))
    return events


async def test_openai_stream_forwards_tool_call_deltas_and_finish_reason(app_client, session, mock_server):
    client, _sm = app_client
    await seed_account(session, mock_server, "acc", "key-ok", 1, group=None)
    await session.commit()

    response = await client.post(
        "/v1/chat/completions",
        json={
            "model": "mock-tool",
            "stream": True,
            "messages": [{"role": "user", "content": "weather?"}],
            "tools": [{"type": "function", "function": {"name": "get_weather", "parameters": {}}}],
        },
    )

    chunks = [data for _event, data in _sse_json(response.text) if data.get("choices")]
    text = "".join(c["choices"][0]["delta"].get("content") or "" for c in chunks)
    calls = [tc for c in chunks for tc in c["choices"][0]["delta"].get("tool_calls", [])]
    assert text == "checking "
    assert calls[0]["id"] == "call_1" and calls[0]["function"]["name"] == "get_weather"
    assert json.loads("".join(tc["function"].get("arguments") or "" for tc in calls)) == {"city": "Cairo"}
    assert [c["choices"][0]["finish_reason"] for c in chunks if c["choices"][0]["finish_reason"]] == ["tool_calls"]
    assert response.text.rstrip().endswith("data: [DONE]")


async def test_openai_non_stream_keeps_tool_calls(app_client, session, mock_server):
    client, _sm = app_client
    await seed_account(session, mock_server, "acc", "key-ok", 1, group=None)
    await session.commit()

    body = (
        await client.post(
            "/v1/chat/completions",
            json={"model": "mock-tool", "messages": [{"role": "user", "content": "weather?"}]},
        )
    ).json()

    choice = body["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    assert choice["message"]["tool_calls"][0]["function"]["name"] == "get_weather"


async def test_anthropic_non_stream_returns_tool_use_blocks(app_client, session, mock_server):
    client, _sm = app_client
    await seed_account(session, mock_server, "acc", "key-ok", 1, group=None)
    await session.commit()

    body = (
        await client.post(
            "/v1/messages",
            json={
                "model": "mock-tool",
                "max_tokens": 100,
                "tools": TOOLS,
                "messages": [{"role": "user", "content": "weather?"}],
            },
        )
    ).json()

    assert body["stop_reason"] == "tool_use"
    assert body["content"][0] == {"type": "text", "text": "checking "}
    tool = body["content"][1]
    assert (tool["type"], tool["id"], tool["name"]) == ("tool_use", "call_1", "get_weather")
    assert tool["input"] == {"city": "Cairo"}


async def test_anthropic_stream_emits_text_then_tool_use_blocks(app_client, session, mock_server):
    client, _sm = app_client
    await seed_account(session, mock_server, "acc", "key-ok", 1, group=None)
    await session.commit()

    response = await client.post(
        "/v1/messages",
        json={
            "model": "mock-tool",
            "max_tokens": 100,
            "stream": True,
            "tools": TOOLS,
            "messages": [{"role": "user", "content": "weather?"}],
        },
    )

    events = _sse_json(response.text)
    names = [name for name, _data in events]
    assert names[0] == "message_start" and names[-1] == "message_stop"
    starts = [(d["index"], d["content_block"]) for n, d in events if n == "content_block_start"]
    assert [(i, b["type"]) for i, b in starts] == [(0, "text"), (1, "tool_use")]
    assert starts[1][1]["id"] == "call_1" and starts[1][1]["name"] == "get_weather"
    stops = [d["index"] for n, d in events if n == "content_block_stop"]
    assert stops == [0, 1]
    deltas = [d["delta"] for n, d in events if n == "content_block_delta"]
    text = "".join(d["text"] for d in deltas if d["type"] == "text_delta")
    args = "".join(d["partial_json"] for d in deltas if d["type"] == "input_json_delta")
    assert text == "checking " and json.loads(args) == {"city": "Cairo"}
    delta = next(d for n, d in events if n == "message_delta")
    assert delta["delta"]["stop_reason"] == "tool_use"
    assert delta["usage"]["output_tokens"] == 4


async def test_anthropic_plain_text_stream_still_has_one_text_block(app_client, session, mock_server):
    client, _sm = app_client
    await seed_account(session, mock_server, "acc", "key-ok", 1, group=None)
    await session.commit()

    response = await client.post(
        "/v1/messages",
        json={"model": "mock-ok", "max_tokens": 10, "stream": True, "messages": [{"role": "user", "content": "hi"}]},
    )

    events = _sse_json(response.text)
    assert [n for n, _d in events if n == "content_block_start"] == ["content_block_start"]
    assert next(d for n, d in events if n == "message_delta")["delta"]["stop_reason"] == "end_turn"
    assert "".join(d["delta"]["text"] for n, d in events if n == "content_block_delta") == "hello"


def test_anthropic_request_translation_keeps_tools_and_tool_results():
    payload = anthropic_request_to_payload(
        {
            "model": "m",
            "max_tokens": 50,
            "system": [{"type": "text", "text": "be brief"}, {"type": "text", "text": "be kind"}],
            "stop_sequences": ["END"],
            "tool_choice": {"type": "any", "disable_parallel_tool_use": True},
            "tools": [*TOOLS, {"type": "web_search_20250305", "name": "web_search"}],
            "messages": [
                {"role": "user", "content": "weather in Cairo?"},
                {
                    "role": "assistant",
                    "content": [
                        {"type": "text", "text": "checking"},
                        {"type": "tool_use", "id": "toolu_1", "name": "get_weather", "input": {"city": "Cairo"}},
                    ],
                },
                {
                    "role": "user",
                    "content": [
                        {"type": "tool_result", "tool_use_id": "toolu_1", "content": [{"type": "text", "text": "30C"}]},
                        {"type": "text", "text": "thanks"},
                        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"}},
                    ],
                },
            ],
        }
    )

    assert payload["messages"][0] == {"role": "system", "content": "be brief\n\nbe kind"}
    assistant = payload["messages"][2]
    assert assistant["content"] == "checking"
    assert assistant["tool_calls"] == [
        {"id": "toolu_1", "type": "function", "function": {"name": "get_weather", "arguments": '{"city": "Cairo"}'}}
    ]
    assert payload["messages"][3] == {"role": "tool", "tool_call_id": "toolu_1", "content": "30C"}
    user = payload["messages"][4]
    assert user["content"][0] == {"type": "text", "text": "thanks"}
    assert user["content"][1] == {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}
    function = {"name": "get_weather", "description": "Weather for a city", "parameters": TOOLS[0]["input_schema"]}
    assert payload["tools"] == [{"type": "function", "function": function}]
    assert payload["tool_choice"] == "required"
    assert payload["parallel_tool_calls"] is False
    assert payload["stop"] == ["END"]


def test_response_to_anthropic_message_maps_stop_reasons():
    class Obj:
        def __init__(self, **kw: Any) -> None:
            self.__dict__.update(kw)

    message = Obj(content="done", tool_calls=None)
    response = Obj(choices=[Obj(message=message, finish_reason="length")])
    out = response_to_anthropic_message(response, "m", {"tokens_in": 1, "tokens_out": 2})
    assert out["stop_reason"] == "max_tokens"
    assert out["content"] == [{"type": "text", "text": "done"}]


async def test_count_tokens_endpoint_estimates_without_a_provider(app_client):
    client, _sm = app_client

    response = await client.post(
        "/v1/messages/count_tokens",
        json={"model": "anything", "messages": [{"role": "user", "content": "hello there"}], "tools": TOOLS},
    )

    assert response.status_code == 200
    assert response.json()["input_tokens"] > 0
