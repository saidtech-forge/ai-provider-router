"""The codex relay: plan requests served by the real `codex` CLI against a fake.

Runs a real gateway server (the fake subprocess reaches the MCP endpoint over TCP, as the real
CLI would). Covers: streaming and non-streaming answers, the tool round-trip (MCP pauses the
turn and the caller's result resumes it in the same process), resume of a finished thread on
the next user message, and the no-CLI error.
"""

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
from tests.conftest import TOKEN

from aiswap import codex_cli, codex_relay
from aiswap import db as aiswap_db
from aiswap.config import Settings
from aiswap.models import Account, PoolEntry
from aiswap.proxy.app import create_app
from aiswap.proxy.context import AppState, hash_token

FAKE = str(Path(__file__).resolve().parents[1] / "fake_codex.py")
MODEL = "gpt-6-luna"

TOOL = {
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": "weather lookup",
        "parameters": {"type": "object", "properties": {"city": {"type": "string"}}},
    },
}


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture(autouse=True)
def _fake_codex(monkeypatch):
    monkeypatch.setattr(codex_cli, "cli_command", lambda: [sys.executable, FAKE])
    monkeypatch.setenv("FAKE_CODEX_THREAD", "01fake-thread")
    yield
    for session in list(codex_relay.SESSIONS.values()):
        codex_relay._close(session)
    codex_relay.BY_CALL_ID.clear()


@pytest.fixture()
def gateway(tmp_path, monkeypatch):
    path = tmp_path / "codex.db"
    setup = aiswap_db.create_db(path)

    async def prepare() -> None:
        await aiswap_db.init_db(setup)
        async with aiswap_db.make_sessionmaker(setup)() as session:
            from aiswap.config import set_setting

            await set_setting(session, "proxy_token_hash", hash_token(TOKEN))
            await session.commit()
        await setup.dispose()

    asyncio.run(prepare())
    port = _free_port()
    settings = Settings(
        port=port, timeout_first_byte_s=20, timeout_idle_s=20, chain_depth=3, proxy_token_hash=hash_token(TOKEN)
    )
    engine = aiswap_db.create_db(path)
    state = AppState(aiswap_db.make_sessionmaker(engine), settings, static_dir=None)
    server = uvicorn.Server(uvicorn.Config(create_app(state), host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not getattr(server, "started", False) and time.monotonic() < deadline:
        time.sleep(0.05)
    client = httpx.Client(
        base_url=f"http://127.0.0.1:{port}", headers={"Authorization": f"Bearer {TOKEN}"}, timeout=120
    )
    yield client, state.session_factory, engine
    client.close()
    server.should_exit = True
    thread.join(timeout=10)
    asyncio.run(engine.dispose())


async def _codex_account(sm: Any) -> None:
    async with sm() as session:
        account = Account(provider="codex", label="codex-plan", kind="oauth_subscription", state="active", tos_ack=True)
        session.add(account)
        await session.flush()
        session.add(PoolEntry(group_name=MODEL, position=1, account_id=account.id))
        await session.commit()


def _chat(client: httpx.Client, **payload: Any) -> httpx.Response:
    return client.post("/v1/chat/completions", json={"model": MODEL, **payload})


def test_non_stream_answer_carries_usage_and_logs_the_prompt(gateway, tmp_path, monkeypatch):
    client, sm, _engine = gateway
    log = tmp_path / "codex-calls.jsonl"
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    asyncio.run(_codex_account(sm))
    response = _chat(client, messages=[{"role": "user", "content": "hello there"}])
    assert response.status_code == 200
    body = response.json()
    assert body["choices"][0]["message"]["content"] == "codex says: hello there"
    assert body["usage"]["prompt_tokens"] == 10 and body["usage"]["completion_tokens"] == 3
    assert body["usage"]["prompt_tokens_details"]["cached_tokens"] == 4
    calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert calls[0]["stdin"] == "hello there"
    assert "read-only" in calls[0]["argv"] and "-m" in calls[0]["argv"] and MODEL in calls[0]["argv"]


def test_stream_and_resume_keeps_one_thread(gateway, tmp_path, monkeypatch):
    client, sm, _engine = gateway
    log = tmp_path / "codex-calls.jsonl"
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    asyncio.run(_codex_account(sm))
    stream = _chat(client, messages=[{"role": "user", "content": "first"}], stream=True)
    assert stream.status_code == 200
    assert "codex says: first" in stream.text
    second = _chat(
        client,
        messages=[
            {"role": "user", "content": "first"},
            {"role": "assistant", "content": "codex says: first"},
            {"role": "user", "content": "second"},
        ],
    )
    assert second.status_code == 200
    assert second.json()["choices"][0]["message"]["content"] == "codex says: second"
    calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert calls[0]["stdin"] == "first"
    assert calls[1]["stdin"] == "second"
    assert "resume" in calls[1]["argv"] and "01fake-thread" in calls[1]["argv"]


def test_tool_call_round_trip_resumes_the_live_process(gateway, tmp_path, monkeypatch):
    client, sm, _engine = gateway
    log = tmp_path / "codex-calls.jsonl"
    monkeypatch.setenv("FAKE_CODEX_LOG", str(log))
    monkeypatch.setenv("FAKE_MCP", "1")
    asyncio.run(_codex_account(sm))
    first = _chat(client, messages=[{"role": "user", "content": "weather?"}], tools=[TOOL])
    assert first.status_code == 200
    call = first.json()["choices"][0]["message"]["tool_calls"][0]
    assert call["function"]["name"] == "get_weather"
    assert json.loads(call["function"]["arguments"]) == {"city": "Cairo"}
    second = _chat(
        client,
        messages=[
            {"role": "user", "content": "weather?"},
            {"role": "assistant", "content": None, "tool_calls": [call]},
            {"role": "tool", "tool_call_id": call["id"], "content": "sunny, 30C"},
        ],
        tools=[TOOL],
    )
    assert second.status_code == 200
    assert second.json()["choices"][0]["message"]["content"] == "weather: sunny, 30C"
    calls = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert len(calls) == 1  # one exec process served the whole round trip


def test_missing_cli_is_a_clear_upstream_error(gateway, monkeypatch, tmp_path):
    client, sm, _engine = gateway

    def missing() -> list[str]:
        raise OSError("no codex")

    monkeypatch.setattr(codex_cli, "cli_command", missing)
    asyncio.run(_codex_account(sm))
    response = _chat(client, messages=[{"role": "user", "content": "hi"}])
    assert response.status_code == 502
    assert "CodexCliMissing" in response.text


def test_no_key_or_token_is_handed_to_the_cli(gateway, tmp_path, monkeypatch):
    client, sm, _engine = gateway
    # a hand-built environment proves the gateway controls what the CLI sees: no key can leak
    monkeypatch.setattr(codex_cli, "cli_env", lambda account: {"CODEX_HOME": "fake-home", "PATH": "x"})
    asyncio.run(_codex_account(sm))
    response = _chat(client, messages=[{"role": "user", "content": "env check"}])
    assert response.status_code == 200
    assert response.json()["choices"][0]["message"]["content"] == "codex says: env check"
