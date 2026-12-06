"""OpenAI protocol: happy path, failover, exhaustion, auth (AC-4/5/6/22)."""

from __future__ import annotations

import json

from sqlalchemy.ext.asyncio import AsyncSession
from tests.conftest import TOKEN, seed_account

from aiswap.models import Cooldown, Notification, UsageEvent


async def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}", "content-type": "application/json"}


async def test_non_stream_happy_path(app_client, session: AsyncSession, mock_server):
    client, _sm = app_client
    await seed_account(session, mock_server, "acc-ok", "key-ok", 1)
    await session.commit()
    response = await client.post(
        "/v1/chat/completions",
        json={"model": "mock-ok", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["model"] == "mock-ok"
    assert body["choices"][0]["message"]["content"] == "hello from mock"
    assert body["usage"]["total_tokens"] == 12
    event = (await session.execute(__import__("sqlalchemy").select(UsageEvent))).scalar_one()
    assert event.status == "ok"
    assert event.tokens_out == 7
    assert event.estimated is False
    assert event.attempt_count == 1


async def test_failover_on_429(app_client, session: AsyncSession, mock_server):
    client, sm = app_client
    await seed_account(session, mock_server, "acc-limited", "key-ratelimit", 1)
    await seed_account(session, mock_server, "acc-good", "key-ok", 2)
    await session.commit()
    response = await client.post(
        "/v1/chat/completions",
        json={"model": "mock-ok", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["choices"][0]["message"]["content"] == "hello from mock"
    event = (await session.execute(__import__("sqlalchemy").select(UsageEvent))).scalar_one()
    assert event.attempt_count == 2
    assert json.loads(event.failover_chain) == ["acc-limited", "acc-good"]
    cooldown = (await session.execute(__import__("sqlalchemy").select(Cooldown))).scalar_one()
    assert cooldown.account_id is not None
    swaps = (
        await session.execute(__import__("sqlalchemy").select(Notification).where(Notification.kind == "swap"))
    ).scalars().all()
    assert any("acc-limited → acc-good" in swap.title for swap in swaps)


async def test_chain_exhausted_openai_envelope(app_client, session: AsyncSession, mock_server):
    client, _sm = app_client
    await seed_account(session, mock_server, "acc-limited", "key-ratelimit", 1)
    await seed_account(session, mock_server, "acc-broken", "key-servererr", 2)
    await session.commit()
    response = await client.post(
        "/v1/chat/completions",
        json={"model": "mock-ok", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert response.status_code == 502
    body = response.json()
    assert body["error"]["type"] == "aiswap_upstream_failure"
    assert "acc-limited: rate_limit" in body["error"]["message"]


async def test_no_pool_404(app_client):
    client, _sm = app_client
    response = await client.post(
        "/v1/chat/completions",
        json={"model": "unknown-model", "messages": []},
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "model_not_found"


async def test_auth_required(app_client, session: AsyncSession, mock_server):
    client, _sm = app_client
    await seed_account(session, mock_server, "acc-ok", "key-ok", 1)
    await session.commit()
    client.headers.pop("Authorization")
    response = await client.post(
        "/v1/chat/completions",
        json={"model": "mock-ok", "messages": []},
    )
    assert response.status_code == 401


async def test_loopback_only(engine, mock_server, test_settings):
    import httpx

    from aiswap.proxy.app import AppState, create_app

    sm = __import__("aiswap").db.make_sessionmaker(engine)
    app = create_app(AppState(sm, test_settings, static_dir=None))
    transport = httpx.ASGITransport(app=app, client=("10.1.2.3", 9999))
    async with httpx.AsyncClient(transport=transport, base_url="http://10.1.2.3:8787") as client:
        client.headers["Authorization"] = f"Bearer {TOKEN}"
        response = await client.get("/v1/models")
        assert response.status_code == 403


async def test_stream_happy_path(app_client, session: AsyncSession, mock_server):
    client, _sm = app_client
    await seed_account(session, mock_server, "acc-ok", "key-ok", 1)
    await session.commit()
    response = await client.post(
        "/v1/chat/completions",
        json={
            "model": "mock-ok",
            "messages": [{"role": "user", "content": "hi"}],
            "stream": True,
        },
    )
    assert response.status_code == 200
    raw = response.text
    assert raw.count("data: ") >= 5
    assert "hel" in raw and "lo" in raw
    assert '"prompt_tokens": 9' in raw or '"prompt_tokens":9' in raw
    assert raw.rstrip().endswith("data: [DONE]")
    event = (await session.execute(__import__("sqlalchemy").select(UsageEvent))).scalar_one()
    assert event.status == "ok"
    assert event.tokens_in == 9
