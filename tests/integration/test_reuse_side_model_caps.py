"""Cost savers against a real listening gateway: reused answers, the side-task model, caps from the CLI."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from tests.conftest import TOKEN, seed_account
from typer.testing import CliRunner

from aiswap import cli, sidemodel
from aiswap import db as aiswap_db
from aiswap.config import Settings
from aiswap.models import Account, AccountQuota, CatalogEntry, PoolEntry, Setting, UsageEvent
from aiswap.proxy.app import create_app
from aiswap.proxy.context import AppState, hash_token

QUESTION = {"model": "mock-ok", "messages": [{"role": "user", "content": "What is 2+2?"}]}
OTHER = {"model": "mock-ok", "messages": [{"role": "user", "content": "What is 2+3?"}]}


@pytest.fixture()
async def reuse_client(engine, mock_server) -> AsyncIterator[tuple[httpx.AsyncClient, Any]]:
    settings = Settings(
        cooldown_default_s=1,
        timeout_connect_s=2,
        timeout_first_byte_s=1,
        timeout_idle_s=1,
        chain_depth=3,
        proxy_token_hash=hash_token(TOKEN),
        reuse_minutes=5,
    )
    sm = aiswap_db.make_sessionmaker(engine)
    app = create_app(AppState(sm, settings, static_dir=None))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8787"
    ) as client:
        client.headers["Authorization"] = f"Bearer {TOKEN}"
        yield client, sm


def text_of(raw: str) -> str:
    parts = []
    for line in raw.splitlines():
        if line.startswith("data:") and line[5:].strip() != "[DONE]":
            choices = json.loads(line[5:]).get("choices") or [{}]
            parts.append(choices[0].get("delta", {}).get("content") or "")
    return "".join(parts)


async def rows_of(sm: Any) -> list[UsageEvent]:
    async with sm() as fresh:
        return (await fresh.execute(select(UsageEvent).order_by(UsageEvent.id))).scalars().all()


# ---- reused answers -------------------------------------------------------------------------


async def test_an_identical_request_gets_the_earlier_answer_without_a_second_call(reuse_client, session, mock_server):
    client, sm = reuse_client
    await seed_account(session, mock_server, "acc", "key-ok", 1)
    await session.commit()

    first = await client.post("/v1/chat/completions", json=QUESTION)
    again = await client.post("/v1/chat/completions", json=QUESTION)

    assert first.status_code == 200 and "x-aiswap-reused" not in first.headers
    assert again.status_code == 200 and again.headers["x-aiswap-reused"] == "hit"
    assert again.json()["choices"] == first.json()["choices"]
    assert again.json()["usage"]["total_tokens"] == first.json()["usage"]["total_tokens"]
    assert len(mock_server.seen) == 1  # the provider was asked once
    rows = await rows_of(sm)
    assert [(row.status, row.attempt_count, row.cost_micros) for row in rows] == [("ok", 1, 0), ("reused", 0, 0)]
    assert rows[1].client_label == rows[0].client_label and rows[1].request_id != rows[0].request_id
    totals = (await client.get("/api/usage")).json()["totals"]
    assert totals["requests"] == 2 and totals["reused"] == 1


async def test_what_is_never_reused(reuse_client, session: AsyncSession, mock_server):
    client, _sm = reuse_client
    account = await seed_account(session, mock_server, "acc", "key-ok", 1)
    session.add(PoolEntry(group_name="mock-truncated", position=1, account_id=account.id, preferred=True))
    await session.commit()
    with_tool = {
        **QUESTION,
        "tools": [{"type": "function", "function": {"name": "read", "parameters": {"type": "object"}}}],
    }
    truncated = {**QUESTION, "model": "mock-truncated"}

    calls = [
        (QUESTION, {}),
        (QUESTION, {"cache-control": "no-cache"}),  # the caller asked for a fresh answer
        (QUESTION, {"x-aiswap-no-reuse": "1"}),
        (OTHER, {}),  # another question
        (with_tool, {}),  # tools: the answer depends on what they did
        (with_tool, {}),
        (truncated, {}),  # a cut-off answer gets a fresh try
        (truncated, {}),
    ]
    for body, headers in calls:
        response = await client.post("/v1/chat/completions", json=body, headers=headers)
        assert response.status_code == 200 and "x-aiswap-reused" not in response.headers, (body, headers)

    assert len(mock_server.seen) == len(calls)


async def test_a_streamed_answer_is_reused_by_streaming_and_plain_callers(reuse_client, session, mock_server):
    client, _sm = reuse_client
    await seed_account(session, mock_server, "acc", "key-ok", 1)
    await session.commit()
    body = {**QUESTION, "stream": True}

    first = await client.post("/v1/chat/completions", json=body)
    again = await client.post("/v1/chat/completions", json=body)
    plain = await client.post("/v1/chat/completions", json=QUESTION)

    assert "x-aiswap-reused" not in first.headers and again.headers["x-aiswap-reused"] == "hit"
    assert text_of(first.text) == text_of(again.text) == "hello" and again.text.rstrip().endswith("data: [DONE]")
    assert '"finish_reason": "stop"' in again.text
    assert plain.headers["x-aiswap-reused"] == "hit"
    assert plain.json()["choices"][0]["message"]["content"] == "hello"
    assert plain.json()["usage"] == {"prompt_tokens": 9, "completion_tokens": 2, "total_tokens": 11}
    assert len(mock_server.seen) == 1


async def test_both_protocols_share_the_answers(reuse_client, session, mock_server):
    client, _sm = reuse_client
    await seed_account(session, mock_server, "acc", "key-ok", 1)
    await session.commit()
    openai = {**QUESTION, "max_tokens": 64}
    anthropic = {"model": "mock-ok", "max_tokens": 64, "messages": [{"role": "user", "content": "What is 2+2?"}]}

    first = await client.post("/v1/chat/completions", json=openai)
    hit = await client.post("/v1/messages", json=anthropic)
    streamed = await client.post("/v1/messages", json={**anthropic, "stream": True})

    assert first.status_code == 200 and hit.headers["x-aiswap-reused"] == "hit"
    assert hit.json()["content"] == [{"type": "text", "text": "hello from mock"}]
    assert hit.json()["stop_reason"] == "end_turn"
    assert hit.json()["usage"] == {
        "input_tokens": 5,
        "output_tokens": 7,
        "cache_read_input_tokens": 0,
        "cache_creation_input_tokens": 0,
    }
    assert streamed.headers["x-aiswap-reused"] == "hit"
    events = [line for line in streamed.text.splitlines() if line.startswith("event:")]
    assert events[0] == "event: message_start" and events[-1] == "event: message_stop"
    assert '"text": "hello from mock"' in streamed.text
    assert len(mock_server.seen) == 1


async def test_a_reused_answer_needs_no_account(reuse_client, session, mock_server):
    client, sm = reuse_client
    account = await seed_account(session, mock_server, "acc", "key-ok", 1)
    await session.commit()
    assert (await client.post("/v1/chat/completions", json=QUESTION)).status_code == 200

    async with sm() as fresh:
        (await fresh.get(Account, account.id)).state = "disabled"  # every account is out of service
        await fresh.commit()

    again = await client.post("/v1/chat/completions", json=QUESTION)

    assert again.status_code == 200 and again.headers["x-aiswap-reused"] == "hit"
    assert (await client.post("/v1/chat/completions", json=OTHER)).status_code == 429  # anything else still needs one


async def test_reuse_switched_off_leaves_every_request_a_real_call(app_client, session, mock_server):
    client, _sm = app_client  # the shared fixture runs with reuse_minutes=0
    await seed_account(session, mock_server, "acc", "key-ok", 1)
    await session.commit()

    for _ in range(2):
        response = await client.post("/v1/chat/completions", json=QUESTION)
        assert response.status_code == 200 and "x-aiswap-reused" not in response.headers

    assert len(mock_server.seen) == 2


# ---- the model side tasks run on ------------------------------------------------------------


async def test_side_tasks_get_the_cheapest_flat_model_and_the_owner_may_choose(session: AsyncSession):
    session.add_all(
        [
            Account(provider="claude-cli", label="claude-max", kind="oauth_subscription", state="active"),
            Account(provider="chatgpt", label="chatgpt-plus", kind="oauth_subscription", state="active"),
            Account(provider="anthropic", label="key", kind="api_key", state="active"),
            Account(
                provider="openai", label="ollama", kind="api_key", state="active", base_url_override="http://localhost:11434/v1"
            ),
            Account(provider="zai", label="zai", kind="api_key", state="active"),
        ]
    )
    await session.flush()

    def priced(provider: str, model_id: str, price_in: int, price_out: int) -> CatalogEntry:
        return CatalogEntry(provider=provider, model_id=model_id, price_in_micros=price_in, price_out_micros=price_out)

    session.add_all(
        [
            CatalogEntry(provider="claude-max", model_id="claude-haiku-4-5"),  # a plan's rows carry no price
            CatalogEntry(provider="claude-max", model_id="claude-sonnet-5"),
            CatalogEntry(provider="claude-max", model_id="claude-fable-9"),  # sorts first by name, costs most
            priced("chatgpt-plus", "gpt-5-mini", 150_000, 600_000),
            priced("key", "claude-haiku-4-5", 1_000_000, 5_000_000),  # micro-USD per 1M tokens
            priced("key", "claude-sonnet-5", 3_000_000, 15_000_000),
            priced("key", "claude-fable-9", 10_000_000, 50_000_000),
            priced("ollama", "llama-small", 0, 0),
            priced("zai", "glm-5.3", 560_000, 1_760_000),
            priced("zai", "glm-flash", 60_000, 200_000),
        ]
    )
    await session.flush()

    async def put(label: str, state: str) -> None:
        (await session.execute(select(Account).where(Account.label == label))).scalar_one().state = state
        await session.flush()

    # plans first; inside them the cheapest, its price taken from wherever the model is priced
    assert await sidemodel.pick(session) == ("gpt-5-mini", "flat-rate plan")
    # a Claude main model keeps Claude company even though the other plan's model is cheaper
    assert await sidemodel.pick(session, main_model="claude-sonnet-5") == ("claude-haiku-4-5", "flat-rate plan")
    # so does any other main model: its family has no flat model, and the cheapest flat one still wins
    assert await sidemodel.pick(session, main_model="glm-5.3") == ("gpt-5-mini", "flat-rate plan")
    # the owner's choice wins when it can still be routed
    assert await sidemodel.pick(session, preferred="glm-flash") == (
        "glm-flash",
        "your choice, $0.06 per 1M input tokens",
    )

    for label in ("claude-max", "chatgpt-plus"):
        await put(label, "disabled")
    assert await sidemodel.pick(session) == ("llama-small", "local server")  # then servers on this PC
    await put("claude-max", "active")  # one plan left: its cheapest model by list price, not by name
    assert await sidemodel.pick(session) == ("claude-haiku-4-5", "flat-rate plan")
    assert await sidemodel.pick(session, main_model="claude-fable-9") == ("claude-haiku-4-5", "flat-rate plan")
    await put("claude-max", "disabled")

    await put("ollama", "disabled")
    assert await sidemodel.pick(session) == ("glm-flash", "$0.06 per 1M input tokens")  # then the cheapest paid one

    await put("zai", "quota_exhausted")
    assert await sidemodel.pick(session) == ("claude-haiku-4-5", "$1.00 per 1M input tokens")
    # the owner's choice can no longer be routed: the automatic pick stands in
    assert await sidemodel.pick(session, preferred="glm-flash") == ("claude-haiku-4-5", "$1.00 per 1M input tokens")


# ---- caps from the CLI ----------------------------------------------------------------------


async def test_caps_are_set_listed_and_removed_and_release_the_account(app_client, session: AsyncSession, mock_server):
    _client, sm = app_client
    account = await seed_account(session, mock_server, "acc-capped", "key-ok", 1, state="disabled")
    account.disabled_reason = "daily_usd cap reached"
    await session.commit()

    assert await cli.caps_apply(sm, account.id, "daily_usd", 2_500_000, "disable") == "acc-capped"

    async with sm() as fresh:
        rows = (await fresh.execute(select(AccountQuota))).scalars().all()
        assert [(row.kind, row.limit_value, row.on_breach) for row in rows] == [("daily_usd", 2_500_000, "disable")]
        assert (await fresh.get(Account, account.id)).state == "active"  # no cap holds it back any more
    assert await cli.caps_overview(sm) == [("acc-capped", "daily_usd", "$2.5", "disable")]

    assert await cli.caps_apply(sm, account.id, "daily_usd", 9_000_000, "demote") == "acc-capped"  # changed in place
    assert await cli.caps_overview(sm) == [("acc-capped", "daily_usd", "$9", "demote")]

    assert await cli.caps_apply(sm, 999, "rpm", 60, "demote") is None  # no such account
    assert await cli.caps_take_off(sm, account.id, "daily_usd") == "acc-capped"
    assert await cli.caps_take_off(sm, account.id, "daily_usd") is None
    assert await cli.caps_overview(sm) == []


# ---- the hour-long cache the provider may refuse ------------------------------------------------


async def test_a_refused_hour_long_marker_is_switched_off_and_announced_once(
    app_client, session: AsyncSession, mock_server, monkeypatch
):
    from aiswap import engine
    from aiswap.proxy import streaming

    client, _sm = app_client
    monkeypatch.setattr(engine, "LONG_CACHE_REFUSED", True)  # the engine retried without the marker
    monkeypatch.setattr(streaming, "_LONG_CACHE_NOTED", False)
    await seed_account(session, mock_server, "acc", "key-ok", 1)
    await session.commit()

    question = {"model": "mock-ok", "messages": [{"role": "user", "content": "hi"}]}
    for _ in range(2):
        assert (await client.post("/v1/chat/completions", json=question)).status_code == 200

    assert (await client.get("/api/settings")).json()["cache_ttl_1h"] is False  # shown at once ...
    async with app_client[1]() as fresh:
        assert (await fresh.execute(select(Setting).where(Setting.key == "cache_ttl_1h"))).scalar_one().value == "false"
    titles = [n["title"] for n in (await client.get("/api/notifications")).json()]
    assert titles.count("1-hour prompt cache switched off") == 1  # ... said once, and it stays off after a restart


def test_the_caps_cli_refuses_what_the_api_refuses():
    runner = CliRunner()

    unknown = runner.invoke(cli.app, ["caps", "set", "4", "--kind", "requests", "--limit", "5"])
    assert unknown.exit_code != 0 and "rpm, daily_requests" in unknown.output
    too_small = runner.invoke(cli.app, ["caps", "set", "4", "--kind", "daily_usd", "--limit", "0"])
    assert too_small.exit_code != 0 and "at least one dollar" in too_small.output
    wrong_breach = runner.invoke(
        cli.app, ["caps", "set", "4", "--kind", "rpm", "--limit", "5", "--on-breach", "ignore"]
    )
    assert wrong_breach.exit_code != 0 and "demote or disable" in wrong_breach.output
