"""Streaming edge cases: mid-stream death → partial; first-byte timeout (AC-19/20)."""

from __future__ import annotations

import json

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from tests.conftest import TOKEN, seed_account

from aiswap import db as aiswap_db
from aiswap.config import Settings
from aiswap.models import UsageEvent
from aiswap.proxy.app import create_app
from aiswap.proxy.context import AppState, hash_token


async def test_mid_stream_death_partial(app_client, session: AsyncSession, mock_server):
    client, _sm = app_client
    await seed_account(session, mock_server, "acc-ok", "key-ok", 1, group="mock-die-stream")
    await session.commit()
    response = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {TOKEN}", "content-type": "application/json"},
        json={"model": "mock-die-stream", "messages": [{"role": "user", "content": "hi"}], "stream": True},
    )
    assert response.status_code == 200
    raw = response.text
    assert '"aiswap_stream_interrupted"' in raw
    assert raw.rstrip().endswith("data: [DONE]")
    event = (await session.execute(select(UsageEvent))).scalar_one()
    assert event.status == "partial"
    assert event.estimated is True
    assert event.tokens_out >= 1


async def test_mid_stream_death_anthropic_error_event(app_client, session: AsyncSession, mock_server):
    client, _sm = app_client
    await seed_account(session, mock_server, "acc-ok", "key-ok", 1, group="mock-die-stream")
    await session.commit()
    response = await client.post(
        "/v1/messages",
        headers={"Authorization": f"Bearer {TOKEN}", "content-type": "application/json"},
        json={
            "model": "mock-die-stream",
            "max_tokens": 50,
            "stream": True,
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert response.status_code == 200
    raw = response.text
    assert "event: error" in raw
    assert "overloaded_error" in raw


def _text_of(raw: str) -> str:
    """The answer text inside an OpenAI-style SSE stream (keep-alive comments and [DONE] left out)."""
    parts = []
    for line in raw.splitlines():
        if line.startswith("data:") and line[5:].strip() != "[DONE]":
            choices = json.loads(line[5:]).get("choices") or [{}]
            parts.append(choices[0].get("delta", {}).get("content") or "")
    return "".join(parts)


async def _stream(client, model: str) -> str:
    response = await client.post(
        "/v1/chat/completions",
        json={"model": model, "messages": [{"role": "user", "content": "hi"}], "stream": True},
    )
    assert response.status_code == 200
    return response.text


async def test_a_quiet_model_writing_a_tool_call_keeps_the_stream_and_keeps_the_client_posted(
    app_client, session: AsyncSession, mock_server
):
    """z.ai sends a whole tool argument in one piece after a long silence (measured: 50 s for 9 KB). The stream
    must survive it, and the client must hear from the gateway meanwhile."""
    client, _sm = app_client
    await seed_account(session, mock_server, "acc-slow-args", "key-ok", 1, group="mock-slow-args")
    await session.commit()

    raw = await _stream(client, "mock-slow-args")

    assert "aiswap_stream_interrupted" not in raw
    assert _text_of(raw) == "hello" and raw.rstrip().endswith("data: [DONE]")
    assert ": keep-alive" in raw  # 0.8 s of silence inside a 1 s idle budget: at least one keep-alive went out
    event = (await session.execute(select(UsageEvent))).scalar_one()
    assert event.status == "ok" and event.estimated is False


async def test_silence_after_the_finish_reason_ends_the_stream_normally(app_client, session, mock_server):
    """The answer is complete but the upstream never sends usage or closes: end cleanly, never with an error."""
    client, _sm = app_client
    await seed_account(session, mock_server, "acc-lingering", "key-ok", 1, group="mock-lingering-finish")
    await session.commit()

    raw = await _stream(client, "mock-lingering-finish")

    assert "aiswap_stream_interrupted" not in raw
    assert _text_of(raw) == "hello" and raw.rstrip().endswith("data: [DONE]")
    assert '"finish_reason": "stop"' in raw
    event = (await session.execute(select(UsageEvent))).scalar_one()
    assert event.status == "ok" and event.estimated is True  # no usage arrived: counted, and flagged as counted


async def test_stall_stream_terminates_with_protocol_error(engine, mock_server):
    """Stalled provider (no chunks within idle timeout) → protocol-native error, never a hang (AC-19)."""
    import httpx

    settings = Settings(
        cooldown_default_s=1,
        timeout_connect_s=2,
        timeout_first_byte_s=1,
        timeout_idle_s=1,
        chain_depth=3,
        proxy_token_hash=hash_token(TOKEN),
    )
    sm = aiswap_db.make_sessionmaker(engine)
    app = create_app(AppState(sm, settings, static_dir=None))
    async with sm() as session:
        await seed_account(session, mock_server, "acc-slow", "key-ok", 1, group="mock-stall-stream")
        await session.commit()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8787") as client:
        client.headers["Authorization"] = f"Bearer {TOKEN}"
        response = await client.post(
            "/v1/chat/completions",
            json={"model": "mock-stall-stream", "messages": [{"role": "user", "content": "hi"}], "stream": True},
        )
    assert response.status_code == 200
    assert '"aiswap_stream_interrupted"' in response.text
    assert ": keep-alive" in response.text  # the client was kept posted until the watchdog gave up
    async with sm() as session:
        events = (await session.execute(select(UsageEvent))).scalars().all()
        assert events
        assert events[0].status == "partial"


async def test_no_eligible_account_429_before_stream(app_client, session: AsyncSession, mock_server):
    client, _sm = app_client
    account = await seed_account(session, mock_server, "acc-limited", "key-ratelimit", 1, group="mock-ok")
    import time

    from aiswap import router as pool_router
    from aiswap.models import Cooldown

    session.add(Cooldown(account_id=account.id, duration_s=60, started_mono=time.monotonic(), reason="seed"))
    account.state = "cooling"
    await session.commit()
    response = await client.post(
        "/v1/chat/completions",
        headers={"Authorization": f"Bearer {TOKEN}", "content-type": "application/json"},
        json={"model": "mock-ok", "messages": [{"role": "user", "content": "hi"}], "stream": True},
    )
    assert response.status_code == 429
    body = json.loads(response.text)
    assert body["error"]["type"] == "rate_limit_error"
    assert pool_router is not None
