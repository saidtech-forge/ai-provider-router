"""Anthropic protocol: translation + SSE event sequence + error envelopes (AC-16)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from tests.conftest import TOKEN, seed_account

from aiswap.models import UsageEvent


async def _post(client: Any, body: dict[str, Any]) -> Any:
    return await client.post(
        "/v1/messages",
        headers={"Authorization": f"Bearer {TOKEN}", "content-type": "application/json"},
        json=body,
    )


async def test_messages_non_stream(app_client, session: AsyncSession, mock_server):
    client, _sm = app_client
    await seed_account(session, mock_server, "acc-ok", "key-ok", 1)
    await session.commit()
    response = await _post(
        client,
        {"model": "mock-ok", "max_tokens": 100, "messages": [{"role": "user", "content": "hi"}]},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["type"] == "message"
    assert body["model"] == "mock-ok"
    assert body["content"][0]["text"] == "hello from mock"
    assert body["usage"]["input_tokens"] == 5
    assert body["stop_reason"] == "end_turn"
    event = (await session.execute(select(UsageEvent))).scalar_one()
    assert event.status == "ok"


async def test_messages_stream_event_sequence(app_client, session: AsyncSession, mock_server):
    client, _sm = app_client
    await seed_account(session, mock_server, "acc-ok", "key-ok", 1)
    await session.commit()
    response = await _post(
        client,
        {
            "model": "mock-ok",
            "max_tokens": 100,
            "stream": True,
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert response.status_code == 200
    raw = response.text
    events = [line.split(": ", 1)[1] for line in raw.splitlines() if line.startswith("event: ")]
    assert events[0] == "message_start"
    assert "content_block_start" in events
    assert "content_block_delta" in events
    assert "content_block_stop" in events
    assert events[-1] == "message_stop"
    assert "text_delta" in raw


async def test_messages_failover(app_client, session: AsyncSession, mock_server):
    client, _sm = app_client
    await seed_account(session, mock_server, "acc-limited", "key-ratelimit", 1)
    await seed_account(session, mock_server, "acc-good", "key-ok", 2)
    await session.commit()
    response = await _post(
        client,
        {"model": "mock-ok", "max_tokens": 100, "messages": [{"role": "user", "content": "hi"}]},
    )
    assert response.status_code == 200
    assert response.json()["content"][0]["text"] == "hello from mock"


async def test_messages_missing_max_tokens_400(app_client):
    client, _sm = app_client
    response = await _post(client, {"model": "mock-ok", "messages": [{"role": "user", "content": "hi"}]})
    assert response.status_code == 400
    assert response.json()["error"]["type"] == "invalid_request_error"


async def test_messages_auth_401(app_client, session: AsyncSession, mock_server):
    client, _sm = app_client
    await seed_account(session, mock_server, "acc-ok", "key-ok", 1)
    await session.commit()
    client.headers.pop("Authorization")
    response = await client.post("/v1/messages", json={"model": "mock-ok", "max_tokens": 1, "messages": []})
    assert response.status_code == 401
    assert response.json()["error"]["type"] == "authentication_error"
