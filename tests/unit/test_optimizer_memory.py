"""Optimizer and memory store unit tests."""

from __future__ import annotations

import sys
from datetime import UTC
from pathlib import Path
from typing import Any

from tests.conftest import TOKEN

from aiswap import memory, optimizer
from aiswap.models import Account

LONG = "x" * 200  # ~50 estimated tokens per result
FAKE = str(Path(__file__).resolve().parents[1] / "fake_codex.py")

OPTIMIZER = {
    "enabled": True,
    "trigger_input_tokens": 100,
    "keep_tool_uses": 2,
    "keep_thinking_turns": 1,
    "clear_at_least_tokens": 50,
}


def _payload(results: int = 4) -> dict[str, Any]:
    messages: list[dict[str, Any]] = [{"role": "user", "content": "plan the work"}]
    for index in range(results):
        messages.append({"role": "assistant", "content": f"turn {index}", "reasoning_content": "t" * 400})
        messages.append({"role": "user", "content": "go on"})
        messages.append({"role": "tool", "tool_call_id": f"call_{index}", "content": f"result-{index} {LONG}"})
    return {"messages": messages}


def test_disabled_leaves_the_payload_alone():
    payload = _payload()
    out = optimizer.optimize_payload(payload, **{**OPTIMIZER, "enabled": False})
    assert out["messages"][3]["content"].startswith("result-")
    assert "optimizer_cleared_tokens" not in out


def test_below_trigger_is_untouched():
    payload = _payload(results=1)
    out = optimizer.optimize_payload(payload, **OPTIMIZER)
    assert all(m.get("content") != optimizer.CLEAR_NOTE for m in out["messages"] if m.get("role") == "tool")


def test_clears_old_results_keeps_recent_and_the_turn_in_progress():
    payload = _payload(results=4)
    out = optimizer.optimize_payload(payload, **OPTIMIZER)
    tools = [m for m in out["messages"] if m.get("role") == "tool"]
    assert tools[0]["content"] == optimizer.CLEAR_NOTE
    assert tools[-2:][0]["content"].startswith("result-2")  # keep_tool_uses=2 keeps the newest two
    assert tools[-1]["content"].startswith("result-3")
    # tool_call ids and roles are intact
    assert [m["tool_call_id"] for m in tools] == [f"call_{i}" for i in range(4)]
    assert out["optimizer_cleared_tokens"] >= 50


def test_thinking_cleared_but_the_last_turn_kept():
    payload = _payload(results=3)
    out = optimizer.optimize_payload(payload, **OPTIMIZER)
    thinking = [m.get("reasoning_content") for m in out["messages"] if m.get("role") == "assistant"]
    assert thinking[-1] == "t" * 400  # keep_thinking_turns=1
    assert thinking[0] == optimizer.THINKING_NOTE


def test_small_clear_frees_nothing_and_history_stays():
    payload = _payload(results=4)
    settings = {**OPTIMIZER, "clear_at_least_tokens": 100_000}
    out = optimizer.optimize_payload(payload, **settings)
    assert all(m.get("content") != optimizer.CLEAR_NOTE for m in out["messages"] if m.get("role") == "tool")
    assert "optimizer_cleared_tokens" not in out


def test_idempotent_second_pass_is_a_noop():
    payload = optimizer.optimize_payload(_payload(), **OPTIMIZER)
    first = payload["optimizer_cleared_tokens"]
    out = optimizer.optimize_payload(payload, **OPTIMIZER)
    assert out["optimizer_cleared_tokens"] == first


SECRET = "mtest" + "-relay-secret"  # noqa: S105 — a fixture handle, not a credential
SECRET2 = "mtest2" + "-relay-secret"  # noqa: S105


async def test_memory_tools_served_through_the_relay_mcp(engine, monkeypatch):
    """memory_enabled adds the memory tools to the relay's MCP surface and they work."""
    from aiswap import db as adb
    from aiswap import relay
    from aiswap.config import Settings
    from aiswap.db import init_db

    await init_db(engine)
    settings = Settings(proxy_token_hash=TOKEN, memory_enabled=True)
    session_obj = relay.Session(
        secret=SECRET, account_id=1, shape=(), tools=[{"name": "ping", "description": "", "inputSchema": {}}]
    )
    relay.SESSIONS[SECRET] = session_obj
    sm = adb.make_sessionmaker(engine)
    listed = await relay.handle_mcp(SECRET, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, sm, settings)
    names = [t["name"] for t in listed["result"]["tools"]]
    assert "ping" in names and "memory_save" in names and "memory_search" in names
    saved = await relay.handle_mcp(
        SECRET,
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "memory_save", "arguments": {"text": "Deploy script lives in ops/deploy.ps1"}},
        },
        sm,
        settings,
    )
    assert saved["result"]["isError"] is False
    found = await relay.handle_mcp(
        SECRET,
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "memory_search", "arguments": {"query": "deploy script"}},
        },
        sm,
        settings,
    )
    assert "ops/deploy.ps1" in found["result"]["content"][0]["text"]
    relay._close(session_obj)


async def test_memory_tools_hidden_when_disabled(engine):
    from aiswap import db as adb
    from aiswap import relay
    from aiswap.config import Settings
    from aiswap.db import init_db

    await init_db(engine)
    settings = Settings(proxy_token_hash=TOKEN, memory_enabled=False)
    session_obj = relay.Session(secret=SECRET2, account_id=1, shape=(), tools=[])
    relay.SESSIONS[SECRET2] = session_obj
    listed = await relay.handle_mcp(
        SECRET2, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, adb.make_sessionmaker(engine), settings
    )
    assert not [t for t in listed["result"]["tools"] if t["name"].startswith("memory_")]
    relay._close(session_obj)

    from aiswap.db import init_db

    await init_db(engine)
    sm = engine  # engine fixture yields AsyncEngine
    from aiswap.db import make_sessionmaker

    async with make_sessionmaker(sm)() as session:
        await memory.save(session, "The deploy script lives in ops/deploy.ps1", "project", "D:/proj", "tool")
        await memory.save(session, "Owner prefers bun over npm", "agent", "opencode", "tool")
        await memory.save(session, "Owner prefers bun over npm", "agent", "opencode", "tool")  # duplicate refreshes
        await session.commit()
        found = await memory.search(session, "deploy script location", "project", "D:/proj")
        assert found and "ops/deploy.ps1" in found[0]["content"]
        assert (await memory.forget(session, "deploy script", "project", "D:/proj")) == 1
        assert await memory.search(session, "deploy script location", "project", "D:/proj") == []
        assert (await memory.count(session)).get("agent") == 1


async def test_injection_rides_into_the_codex_cli(engine, monkeypatch):
    """The recall block is prepended to what the CLI actually receives."""
    from aiswap import codex_cli, codex_relay
    from aiswap.config import Settings

    monkeypatch.setattr(codex_cli, "cli_command", lambda: [sys.executable, FAKE])
    monkeypatch.setenv("FAKE_CODEX_THREAD", "01fake-thread")
    settings = Settings(proxy_token_hash=TOKEN, memory_enabled=True, timeout_first_byte_s=20, timeout_idle_s=20)
    account = Account(provider="codex", id=1, label="codex-plan", kind="oauth_subscription", state="active")
    payload = {"model": "gpt-6-luna", "messages": [{"role": "user", "content": "hello"}]}
    chunks = [chunk async for chunk in codex_relay.stream_chunks(account, payload, settings, "REMEMBER-BLOCK")]
    text = "".join(
        (getattr(c.choices[0].delta, "content", "") or "") for c in chunks if getattr(c, "choices", None)
    )
    session_obj = next(iter(codex_relay.SESSIONS.values()), None)
    if session_obj:
        codex_relay._close(session_obj)
    assert "codex says:" in text
    assert "REMEMBER-BLOCK" in text


async def test_extraction_saves_facts(engine, mock_server, monkeypatch):
    from sqlalchemy import select
    from tests.conftest import seed_account

    from aiswap import engine as engine_mod
    from aiswap.config import Settings
    from aiswap.db import make_sessionmaker

    sm = make_sessionmaker(engine)
    async with sm() as session:
        await seed_account(session, mock_server, "acc", "key-ok", 1, group=None)
        await session.commit()
        account = (await session.execute(select(Account))).scalars().one()
    settings = Settings(proxy_token_hash=TOKEN, memory_enabled=True, memory_extraction=True)
    monkeypatch.setattr(
        engine_mod, "response_text", lambda _r: '{"facts": ["The deploy script lives in ops/deploy.ps1"]}'
    )
    await memory._extract(
        sm,
        settings,
        account,
        "key-ok",
        "mock-ok",
        "Working directory: D:\\proj",
        "User: where is deploy?\nAssistant: ops/deploy.ps1",
    )
    async with sm() as check:
        found = await memory.search(check, "deploy script", "project", "D:\\proj")
    assert found and "ops/deploy.ps1" in found[0]["content"]

async def test_memory_api_endpoints(app_client, session):
    client, _sm = app_client
    await memory.save(session, "The deploy script lives in ops/deploy.ps1", "project", "D:/proj", "manual")
    await session.commit()
    listing = await client.get("/api/memory")
    assert listing.status_code == 200
    body = listing.json()
    assert body["counts"].get("project") == 1
    assert any("ops/deploy.ps1" in m["content"] for m in body["memories"])
    found = (await client.get("/api/memory", params={"q": "deploy script"})).json()
    assert any("ops/deploy.ps1" in m["content"] for m in found["memories"])
    removed = (await client.delete("/api/memory", params={"q": "deploy script"})).json()
    assert removed["removed"] == 1
    cleared = (await client.get("/api/memory")).json()
    assert cleared["counts"].get("project", 0) == 0


async def test_embeddings_blend_into_recall(engine, monkeypatch):
    """With memory_embedding set, vectors are stored and a semantic-only hit is recalled."""
    from aiswap.config import Settings
    from aiswap.db import init_db, make_sessionmaker

    await init_db(engine)
    settings = Settings(proxy_token_hash=TOKEN, memory_enabled=True, memory_embedding="text-embedding-3-small")

    async def fake_embed(factory, _settings, content: str):
        lowered = content.lower()
        if "xray" in lowered:
            return [0.0, 1.0]
        return [1.0, 0.0]  # alpha memory and the query share this vector

    monkeypatch.setattr(memory, "embed", fake_embed)
    sm = make_sessionmaker(engine)
    async with sm() as s:
        a = await memory.save(s, "alpha beta gamma", "agent", "tester", "manual")
        await s.commit()
        await memory.attach_embedding(sm, settings, a, "alpha beta gamma")
        b = await memory.save(s, "xray yankee zulu", "agent", "tester", "manual")
        await s.commit()
        await memory.attach_embedding(sm, settings, b, "xray yankee zulu")
    async with sm() as s:
        # no keyword overlap at all: only the stored vector can find it
        found = await memory.search(s, "qqq zzz", "agent", "tester", session_factory=sm, settings=settings)
    assert found and found[0]["content"] == "alpha beta gamma"


async def test_usage_limits_endpoint(app_client, session, mock_server, monkeypatch):
    """The limits view: caps with used and remaining, plan windows, today/month usage."""
    from datetime import datetime

    from tests.conftest import seed_account

    from aiswap.models import AccountQuota, UsageEvent

    account = await seed_account(session, mock_server, "acc", "key-ok", 1, group=None)
    session.add(AccountQuota(account_id=account.id, kind="daily_usd", limit_value=10_000_000, on_breach="demote"))
    from aiswap import balances

    async def fake_fetch(acct: Any, key: str) -> dict[str, Any]:
        return {"remaining_usd": 12.5, "currency": "USD"}

    monkeypatch.setattr(balances, "fetch", fake_fetch)
    session.add(
        UsageEvent(
            account_id=account.id,
            request_id="r1",
            pool="mock-ok",
            requested_model="mock-ok",
            served_model="openai/mock-ok",
            tokens_in=10,
            tokens_out=5,
            cost_micros=2_000_000,
            ts=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            status="ok",
        )
    )
    await session.commit()
    body = (await app_client[0].get("/api/usage/limits")).json()
    mine = next(a for a in body["accounts"] if a["label"] == "acc")
    assert mine["kind"] == "api_key"
    assert mine["provider_balance"] == {"remaining_usd": 12.5, "currency": "USD"}
    assert mine["today"]["requests"] == 1 and mine["today"]["cost_micros"] == 2_000_000
    cap = next(c for c in mine["caps"] if c["kind"] == "daily_usd")
    assert cap == {"kind": "daily_usd", "limit": 10_000_000, "used": 2_000_000, "remaining": 8_000_000}


def test_entities_and_scope():
    found = memory.entities_in("Deploy script lives in D:/proj")
    assert "D:/proj" in found or any("proj" in entity for entity in found)
    assert memory.scope_for("opencode", "Working directory: D:\\proj") == ("project", "D:\\proj")
    assert memory.scope_for("opencode", "no folder here") == ("agent", "opencode")
