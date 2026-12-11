"""Claude plan sessions, against a real listening gateway and a fake `claude` that speaks stream-json and MCP."""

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

from aiswap import catalog, claude_cli, relay, subscriptions
from aiswap import db as aiswap_db
from aiswap.config import Settings, set_setting
from aiswap.models import CatalogEntry
from aiswap.proxy.app import create_app
from aiswap.proxy.context import AppState, hash_token

TOKEN = "relay-test-token"  # noqa: S105
FAKE = str(Path(__file__).resolve().parents[1] / "fake_claude.py")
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
MODELS = ("relay-one", "relay-two", "relay-early", "sonnet", "fake-think", "fake-websearch", "fake-learn")


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture()
def server_loop() -> list[asyncio.AbstractEventLoop]:
    return []


@pytest.fixture()
def gateway(tmp_path, monkeypatch, server_loop):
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
    gateway_engine = aiswap_db.create_db(path)
    state = AppState(aiswap_db.make_sessionmaker(gateway_engine), settings, static_dir=None)
    server = uvicorn.Server(uvicorn.Config(create_app(state), host="127.0.0.1", port=port, log_level="error"))

    async def serve() -> None:
        server_loop.append(asyncio.get_running_loop())
        await server.serve()

    thread = threading.Thread(target=asyncio.run, args=(serve(),), daemon=True)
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
    monkeypatch.setenv("FAKE_MCP", "1")
    monkeypatch.setattr(claude_cli, "cli_command", lambda: [sys.executable, FAKE])
    monkeypatch.setattr(subscriptions, "_cli_version", lambda _name: (True, "9.9.9 (fake)"))
    client = httpx.Client(base_url=f"http://127.0.0.1:{port}", headers={"Authorization": f"Bearer {TOKEN}"}, timeout=60)
    plan = client.post("/api/subscriptions/claude/connect", json={"acknowledge_terms": True}).json()
    for model in MODELS:
        client.put(
            f"/api/pools/{model}", json={"entries": [{"account_id": plan["id"], "position": 1, "preferred": True}]}
        )
    yield client, log, state, path
    client.close()
    server.should_exit = True
    thread.join(timeout=10)
    asyncio.run(gateway_engine.dispose())


def _calls(log: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def _chat(client: httpx.Client, model: str, messages: list[dict[str, Any]], **extra: Any) -> httpx.Response:
    return client.post("/v1/chat/completions", json={"model": model, "messages": messages, **extra})


def _wait_for(condition: Any, seconds: float = 10) -> None:
    deadline = time.monotonic() + seconds
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.05)


# ---- tool relay -----------------------------------------------------------------------------------


def test_a_tool_call_goes_back_to_the_caller_and_its_result_comes_back_to_claude(gateway):
    client, log, _state, _path = gateway
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": "You help.\n<env>\n  Working directory: D:\\work\\proj\n</env>"},
        {"role": "user", "content": "Weather in Cairo?"},
    ]

    first = _chat(client, "relay-one", messages, tools=TOOLS).json()

    choice = first["choices"][0]
    assert choice["finish_reason"] == "tool_calls"
    assert choice["message"]["content"] == "Let me check. "
    call = choice["message"]["tool_calls"][0]
    assert (call["id"], call["function"]["name"], json.loads(call["function"]["arguments"])) == (
        "toolu_a1",
        "get_weather",
        {"city": "Cairo"},
    )
    started = _calls(log)[0]
    assert started["tools"] == ["get_weather"]
    argv = started["argv"]
    assert argv[argv.index("--tools") + 1] == "WebSearch,WebFetch" and "--strict-mcp-config" in argv
    assert argv[argv.index("--allowedTools") + 1] == "WebSearch,WebFetch,mcp__aiswap__*"
    assert argv[argv.index("--setting-sources") + 1] == "project" and "--settings" in argv
    assert started["stdin"].startswith("[Environment note: the user's project folder is D:\\work\\proj.")

    messages += [
        {"role": "assistant", "content": "Let me check. ", "tool_calls": [call]},
        {"role": "tool", "tool_call_id": "toolu_a1", "content": "Sunny, 31 C"},
    ]
    second = _chat(client, "relay-one", messages, tools=TOOLS).json()

    assert second["choices"][0]["finish_reason"] == "stop"
    assert second["choices"][0]["message"]["content"] == "OK. Done: Sunny, 31 C"
    assert len(_calls(log)) == 1  # the same CLI turn continued; nothing was resent
    events = client.get("/api/usage/events").json()["rows"]
    assert [e["account_label"] for e in events] == ["claude-max", "claude-max"]


@pytest.mark.parametrize("model", ["relay-two", "relay-early"])
def test_two_tool_calls_in_one_turn_get_their_own_results(gateway, model):
    client, _log, _state, _path = gateway
    messages: list[dict[str, Any]] = [{"role": "user", "content": "Weather in Cairo and Riyadh?"}]

    first = _chat(client, model, messages, tools=TOOLS, stream=True)
    chunks = [json.loads(line[6:]) for line in first.text.splitlines() if line.startswith("data: {")]
    deltas = [c["choices"][0]["delta"] for c in chunks if c.get("choices")]
    calls = [tc for d in deltas for tc in d.get("tool_calls", [])]
    assert [c["id"] for c in calls] == ["toolu_a1", "toolu_b1"]
    assert any(c["choices"][0]["finish_reason"] == "tool_calls" for c in chunks if c.get("choices"))

    messages += [
        {"role": "assistant", "content": None, "tool_calls": calls},
        {"role": "tool", "tool_call_id": "toolu_b1", "content": "Hot, 40 C"},  # answered out of order
        {"role": "tool", "tool_call_id": "toolu_a1", "content": "Sunny, 31 C"},
    ]
    second = _chat(client, model, messages, tools=TOOLS).json()

    assert second["choices"][0]["message"]["content"] == "OK. Done: Sunny, 31 C | Hot, 40 C"


def test_anthropic_clients_get_tool_use_blocks_and_user_text_next_to_results_reaches_claude(gateway):
    client, _log, _state, _path = gateway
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
        {
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": tool["id"], "content": "Rain"},
                {"type": "text", "text": "<system-reminder>be short</system-reminder>"},
            ],
        },
    ]
    second = client.post("/v1/messages", json=body).json()
    assert second["stop_reason"] == "end_turn"
    assert second["content"][0]["text"] == "OK. Done: Rain\n\n<system-reminder>be short</system-reminder>"


# ---- live conversations -------------------------------------------------------------------------------


def test_the_next_message_goes_into_the_same_process_without_replay(gateway):
    client, log, _state, _path = gateway
    messages: list[dict[str, Any]] = [{"role": "system", "content": "be brief"}, {"role": "user", "content": "hi"}]
    first = _chat(client, "sonnet", messages).json()
    messages += [
        {"role": "assistant", "content": first["choices"][0]["message"]["content"]},
        {"role": "user", "content": "and now?"},
    ]

    second = _chat(client, "sonnet", messages)

    assert second.status_code == 200
    calls = _calls(log)
    assert [c["turn"] for c in calls] == [1, 2] and calls[0]["pid"] == calls[1]["pid"]
    assert calls[1]["stdin"] == "and now?"  # only the new message, not the whole chat again


def test_an_edited_conversation_starts_fresh_with_the_history_replayed(gateway):
    client, log, _state, _path = gateway
    _chat(client, "sonnet", [{"role": "user", "content": "hi"}])
    edited = [
        {"role": "user", "content": "hello instead"},
        {"role": "assistant", "content": "hello"},
        {"role": "user", "content": "next"},
    ]

    assert _chat(client, "sonnet", edited).status_code == 200

    calls = _calls(log)
    assert calls[-1]["pid"] != calls[0]["pid"]
    assert "[user]\nhello instead" in calls[-1]["stdin"] and calls[-1]["stdin"].endswith("calling tools when needed.")


def test_a_forgotten_session_is_replayed_as_a_transcript(gateway, server_loop):
    client, log, _state, _path = gateway
    messages: list[dict[str, Any]] = [{"role": "user", "content": "Weather in Cairo?"}]
    first = _chat(client, "relay-one", messages, tools=TOOLS).json()
    call = first["choices"][0]["message"]["tool_calls"][0]

    async def forget() -> None:  # as if the gateway restarted
        for session in list(relay.SESSIONS.values()):
            relay._close(session)

    # on the server's loop: it owns the pipes and futures, and asyncio is not thread-safe
    asyncio.run_coroutine_threadsafe(forget(), server_loop[0]).result(timeout=10)

    messages += [
        {"role": "assistant", "content": None, "tool_calls": [call]},
        {"role": "tool", "tool_call_id": call["id"], "content": "Sunny"},
    ]
    second = _chat(client, "relay-one", messages, tools=TOOLS)

    assert second.status_code == 200
    replay = _calls(log)[-1]["stdin"]
    assert "[assistant called tool get_weather with" in replay and "[tool result]\nSunny" in replay


def test_a_spare_process_serves_the_next_new_conversation(gateway):
    client, log, _state, _path = gateway
    _chat(client, "sonnet", [{"role": "system", "content": "s"}, {"role": "user", "content": "first chat"}])
    _wait_for(lambda: any(s.spare for s in relay.SESSIONS.values()))
    spare = next(s for s in relay.SESSIONS.values() if s.spare)
    time.sleep(1.5)  # longer than the threshold below: the spare spends part of it starting up

    _chat(client, "sonnet", [{"role": "system", "content": "s"}, {"role": "user", "content": "second chat"}])

    first, second = _calls(log)
    assert second["pid"] != first["pid"]
    assert second["waited_s"] >= 0.5  # it was already running before the request: the spare, not a new start
    assert not spare.spare and spare.alive()


# ---- what Claude sends back ---------------------------------------------------------------------


def test_images_reach_claude(gateway):
    client, log, _state, _path = gateway
    image = "data:image/png;base64,iVBORw0KGgo="
    content = [{"type": "text", "text": "what is this?"}, {"type": "image_url", "image_url": {"url": image}}]

    assert _chat(client, "sonnet", [{"role": "user", "content": content}]).status_code == 200

    sent = _calls(log)[-1]
    assert sent["images"] == [
        {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "iVBORw0KGgo="}}
    ]
    assert sent["stdin"] == "what is this?"


def test_thinking_comes_back_to_openai_and_anthropic_clients(gateway):
    client, _log, _state, _path = gateway

    plain = _chat(client, "fake-think", [{"role": "user", "content": "7*6?"}]).json()
    assert plain["choices"][0]["message"]["reasoning_content"] == "7*6 is 42."
    assert plain["choices"][0]["message"]["content"] == "42"

    streamed = client.post(
        "/v1/messages",
        json={
            "model": "fake-think",
            "max_tokens": 50,
            "stream": True,
            "messages": [{"role": "user", "content": "7*6?"}],
        },
    )
    events = [json.loads(line[6:]) for line in streamed.text.splitlines() if line.startswith("data: ")]
    blocks = [e["content_block"]["type"] for e in events if e.get("type") == "content_block_start"]
    deltas = [e["delta"] for e in events if e.get("type") == "content_block_delta"]
    assert blocks == ["thinking", "text"]
    assert {"type": "thinking_delta", "thinking": "7*6 is 42."} in deltas
    assert {"type": "signature_delta", "signature": "sig-abc"} in deltas


def test_effort_reaches_the_cli_from_openai_and_anthropic_clients(gateway):
    client, log, _state, _path = gateway
    _chat(client, "sonnet", [{"role": "user", "content": "a"}], reasoning_effort="high")
    client.post(
        "/v1/messages",
        json={
            "model": "sonnet",
            "max_tokens": 50,
            "thinking": {"type": "enabled", "budget_tokens": 3000},
            "messages": [{"role": "user", "content": "b"}],
        },
    )

    efforts = [c["argv"][c["argv"].index("--effort") + 1] for c in _calls(log)]
    assert efforts == ["high", "low"]


def test_claude_own_web_search_does_not_end_the_turn(gateway):
    client, _log, _state, _path = gateway

    body = _chat(client, "fake-websearch", [{"role": "user", "content": "news?"}], tools=TOOLS).json()

    assert body["choices"][0]["finish_reason"] == "stop"
    assert body["choices"][0]["message"]["content"] == "found it on the web"
    assert "tool_calls" not in body["choices"][0]["message"]


def test_web_tools_can_be_switched_off(gateway):
    client, log, _state, _path = gateway
    assert client.patch("/api/settings", json={"plan_web_tools": False}).json()["plan_web_tools"] is False

    _chat(client, "sonnet", [{"role": "user", "content": "x"}])

    argv = _calls(log)[-1]["argv"]
    assert argv[argv.index("--tools") + 1] == "" and "--allowedTools" not in argv


# ---- usage, models, self-check ------------------------------------------------------------------


def test_plan_usage_is_shown_on_the_account(gateway):
    client, _log, _state, _path = gateway
    _chat(client, "sonnet", [{"role": "user", "content": "x"}])

    account = next(a for a in client.get("/api/accounts").json() if a["provider"] == "claude-cli")

    usage = account["plan_usage"]
    assert usage["windows"]["five_hour"]["utilization"] == 0.25
    assert usage["windows"]["seven_day"]["resets_at"].startswith("2030-")


def test_a_model_the_cli_reports_joins_the_catalogue(gateway):
    client, _log, _state, path = gateway
    _chat(client, "fake-learn", [{"role": "user", "content": "x"}])
    assert (1, "claude-learned-9") in relay.LEARNED or any(m == "claude-learned-9" for _a, m in relay.LEARNED)

    async def flush() -> list[str]:
        engine = aiswap_db.create_db(path)
        async with aiswap_db.make_sessionmaker(engine)() as session:
            await catalog.add_learned_models(session)
            await session.commit()
            rows = (await session.execute(__import__("sqlalchemy").select(CatalogEntry.model_id))).scalars().all()
        await engine.dispose()
        return list(rows)

    assert "claude-learned-9" in asyncio.run(flush())


def test_the_self_check_runs_a_tool_round_trip_and_is_shown_on_the_card(gateway):
    client, _log, _state, _path = gateway

    record = client.post("/api/subscriptions/claude/check").json()

    assert record["ok"] is True and record["version"] == "9.9.9 (fake)"
    card = next(s for s in client.get("/api/subscriptions").json() if s["id"] == "claude")
    assert card["check"]["ok"] is True
    notes = [n["title"] for n in client.get("/api/notifications").json()]
    assert "Claude CLI 9.9.9 (fake): plan sessions work" in notes


def test_the_relay_endpoint_rejects_unknown_secrets_and_other_hosts(gateway):
    client, _log, _state, _path = gateway
    assert (
        client.post("/mcp/relay/not-a-session", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 404
    )
    _chat(client, "relay-one", [{"role": "user", "content": "x"}], tools=TOOLS)
    secret = next(iter(relay.SESSIONS))
    remote = client.post(
        f"/mcp/relay/{secret}", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers={"host": "evil.example"}
    )
    assert remote.status_code == 404


def test_helpers():
    assert relay.client_workdir("Primary working directory: C:\\a") == "C:\\a"
    assert relay.client_workdir("# Current Working Directory (c:/b) Files") == "c:/b"
    assert relay.transcript({"messages": [{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}]}) == (
        "s",
        "hi",
    )
    assert relay.mcp_tools({"tools": TOOLS})[0]["inputSchema"]["properties"]["city"] == {"type": "string"}
    assert (
        relay.effort({"reasoning_effort": "minimal"}) == "low" and relay.effort({"reasoning_effort": "bogus"}) is None
    )


def test_a_large_tool_result_does_not_end_the_session(gateway):
    client, _log, _state, _path = gateway
    messages: list[dict[str, Any]] = [{"role": "user", "content": "Weather in Cairo?"}]
    call = _chat(client, "relay-one", messages, tools=TOOLS).json()["choices"][0]["message"]["tool_calls"][0]
    big = "x" * 200_000  # the CLI echoes a tool result back on one line

    messages += [
        {"role": "assistant", "content": None, "tool_calls": [call]},
        {"role": "tool", "tool_call_id": call["id"], "content": big},
    ]
    second = _chat(client, "relay-one", messages, tools=TOOLS)

    assert second.status_code == 200, second.text
    assert second.json()["choices"][0]["message"]["content"] == f"OK. Done: {big}"

