"""Tool relay: agent requests served by a Claude plan through the CLI, against a real listening gateway."""

from __future__ import annotations

import asyncio
import json
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn

from aiswap import claude_cli, relay, subscriptions
from aiswap import db as aiswap_db
from aiswap.config import Settings, set_setting
from aiswap.proxy.app import create_app
from aiswap.proxy.context import AppState, hash_token

TOKEN = "relay-test-token"  # noqa: S105
FAKE = str(Path(__file__).resolve().parents[1] / "fake_claude_relay.py")
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_weather",
            "description": "Weather for a city",
            "parameters": {"type": "object", "properties": {"city": {"type": "string"}}},
        },
    }
]


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture()
def gateway(tmp_path, monkeypatch):
    path = tmp_path / "relay.db"
    setup = aiswap_db.create_db(path)

    async def prepare() -> None:
        await aiswap_db.init_db(setup)
        async with aiswap_db.make_sessionmaker(setup)() as session:
            await set_setting(session, "proxy_token_hash", hash_token(TOKEN))
            await session.commit()
        await setup.dispose()

    asyncio.run(prepare())
    port = _free_port()
    settings = Settings(
        port=port, timeout_first_byte_s=20, timeout_idle_s=20, chain_depth=3, proxy_token_hash=hash_token(TOKEN)
    )
    app = create_app(AppState(aiswap_db.make_sessionmaker(aiswap_db.create_db(path)), settings, static_dir=None))
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not getattr(server, "started", False) and time.monotonic() < deadline:
        time.sleep(0.05)

    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / ".credentials.json").write_text(
        json.dumps({"claudeAiOauth": {"accessToken": "x", "subscriptionType": "max"}})
    )
    log = tmp_path / "relay-calls.jsonl"
    monkeypatch.setenv("AISWAP_FAKE_HOME", str(home))
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    monkeypatch.setattr(claude_cli, "cli_command", lambda: [sys.executable, FAKE])
    monkeypatch.setattr(subscriptions, "_cli_version", lambda _name: (True, "fake"))
    client = httpx.Client(base_url=f"http://127.0.0.1:{port}", headers={"Authorization": f"Bearer {TOKEN}"}, timeout=60)
    plan = client.post("/api/subscriptions/claude/connect", json={"acknowledge_terms": True}).json()
    for model in ("relay-one", "relay-two"):
        client.put(
            f"/api/pools/{model}", json={"entries": [{"account_id": plan["id"], "position": 1, "preferred": True}]}
        )
    yield client, log
    client.close()
    server.should_exit = True
    thread.join(timeout=10)


def _calls(log: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def _chat(client: httpx.Client, model: str, messages: list[dict[str, Any]], **extra: Any) -> httpx.Response:
    return client.post("/v1/chat/completions", json={"model": model, "messages": messages, "tools": TOOLS, **extra})


def test_a_tool_call_goes_back_to_the_caller_and_its_result_comes_back_to_claude(gateway):
    client, log = gateway
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": "You help.\n<env>\n  Working directory: D:\\work\\proj\n</env>"},
        {"role": "user", "content": "Weather in Cairo?"},
    ]

    first = _chat(client, "relay-one", messages).json()

    choice = first["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    assert choice["message"]["content"] == "Let me check. "
    call = choice["message"]["tool_calls"][0]
    assert (call["id"], call["function"]["name"], json.loads(call["function"]["arguments"])) == (
        "toolu_a",
        "get_weather",
        {"city": "Cairo"},
    )
    started = _calls(log)[0]
    assert started["tools"] == ["get_weather"]
    argv = started["argv"]
    assert argv[argv.index("--tools") + 1] == "" and "--strict-mcp-config" in argv
    assert argv[argv.index("--allowedTools") + 1] == "mcp__aiswap__*"
    assert argv[argv.index("--setting-sources") + 1] == "project" and "--settings" in argv
    assert started["stdin"].startswith("[Environment note: the user's project folder is D:\\work\\proj.")

    messages += [
        {"role": "assistant", "content": "Let me check. ", "tool_calls": [call]},
        {"role": "tool", "tool_call_id": "toolu_a", "content": "Sunny, 31 C"},
    ]
    second = _chat(client, "relay-one", messages).json()

    assert second["choices"][0]["finish_reason"] == "stop"
    assert second["choices"][0]["message"]["content"] == "Done: Sunny, 31 C"
    assert len(_calls(log)) == 1  # the same CLI process continued; no second run
    events = client.get("/api/usage/events").json()["rows"]
    assert [e["account_label"] for e in events] == ["claude-max", "claude-max"]


def test_two_tool_calls_in_one_turn_get_their_own_results(gateway):
    client, _log = gateway
    messages: list[dict[str, Any]] = [{"role": "user", "content": "Weather in Cairo and Riyadh?"}]

    first = _chat(client, "relay-two", messages, stream=True)
    chunks = [json.loads(line[6:]) for line in first.text.splitlines() if line.startswith("data: {")]
    deltas = [c["choices"][0]["delta"] for c in chunks if c.get("choices")]
    calls = [tc for d in deltas for tc in d.get("tool_calls", [])]
    assert [c["id"] for c in calls] == ["toolu_a", "toolu_b"]
    assert any(c["choices"][0]["finish_reason"] == "tool_calls" for c in chunks if c.get("choices"))

    messages += [
        {"role": "assistant", "content": None, "tool_calls": calls},
        {"role": "tool", "tool_call_id": "toolu_b", "content": "Hot, 40 C"},  # answered out of order
        {"role": "tool", "tool_call_id": "toolu_a", "content": "Sunny, 31 C"},
    ]
    second = _chat(client, "relay-two", messages).json()

    assert second["choices"][0]["message"]["content"] == "Done: Sunny, 31 C | Hot, 40 C"


def test_anthropic_clients_get_tool_use_blocks_from_the_relay(gateway):
    client, _log = gateway
    body = {
        "model": "relay-one",
        "max_tokens": 100,
        "tools": [{"name": "get_weather", "input_schema": {"type": "object"}}],
        "messages": [{"role": "user", "content": "Weather?"}],
    }

    first = client.post("/v1/messages", json=body).json()

    assert first["stop_reason"] == "tool_use"
    tool = next(b for b in first["content"] if b["type"] == "tool_use")
    body["messages"] += [
        {"role": "assistant", "content": first["content"]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tool["id"], "content": "Rain"}]},
    ]
    second = client.post("/v1/messages", json=body).json()
    assert second["stop_reason"] == "end_turn" and second["content"][0]["text"] == "Done: Rain"


def test_a_forgotten_session_is_replayed_as_a_transcript(gateway):
    client, log = gateway
    messages: list[dict[str, Any]] = [{"role": "user", "content": "Weather in Cairo?"}]
    first = _chat(client, "relay-one", messages).json()
    call = first["choices"][0]["message"]["tool_calls"][0]
    for session in list(relay.SESSIONS.values()):  # as if the gateway restarted
        relay._close(session)
    relay.SESSIONS.clear()

    messages += [
        {"role": "assistant", "content": None, "tool_calls": [call]},
        {"role": "tool", "tool_call_id": call["id"], "content": "Sunny"},
    ]
    second = _chat(client, "relay-one", messages)

    assert second.status_code == 200
    replay = _calls(log)[-1]["stdin"]
    assert "[assistant called tool get_weather with" in replay and "[tool result]\nSunny" in replay


def test_the_relay_endpoint_rejects_unknown_secrets_and_other_hosts(gateway):
    client, _log = gateway
    assert (
        client.post("/mcp/relay/not-a-session", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 404
    )
    _chat(client, "relay-one", [{"role": "user", "content": "x"}])
    secret = next(iter(relay.SESSIONS))
    remote = client.post(
        f"/mcp/relay/{secret}", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers={"host": "evil.example"}
    )
    assert remote.status_code == 404


def test_transcript_and_workdir_helpers():
    assert relay.client_workdir("Primary working directory: C:\\a") == "C:\\a"
    assert relay.client_workdir("# Current Working Directory (c:/b) Files") == "c:/b"
    system, text = relay.transcript(
        {"messages": [{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}]}
    )
    assert (system, text) == ("s", "hi")
    assert relay.mcp_tools({"tools": TOOLS})[0]["inputSchema"]["properties"]["city"] == {"type": "string"}
