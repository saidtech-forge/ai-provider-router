"""Accounts flow: add→verify→disable→skip→remove cascade; oauth gating; secret scan (AC-1/13, US3)."""

from __future__ import annotations

import json

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from tests.conftest import TOKEN, seed_account

from aiswap import secrets
from aiswap.models import Account, PoolEntry


async def test_add_verify_disable_remove_cascade(app_client, session: AsyncSession, mock_server):
    client, sm = app_client
    response = await client.post(
        "/api/accounts",
        headers={"Authorization": f"Bearer {TOKEN}"},
        json={"provider": "openai", "label": "acc-new", "api_key": "key-ok", "base_url_override": mock_server.base_url},
    )
    assert response.status_code == 201
    account_id = response.json()["id"]

    verify = await client.post(f"/api/accounts/{account_id}/verify")
    assert verify.json()["ok"] is True

    accounts = (await client.get("/api/accounts")).json()
    assert accounts[0]["state"] == "active"

    disabled = await client.patch(f"/api/accounts/{account_id}", json={"enabled": False})
    assert disabled.json()["state"] == "disabled"

    removed = await client.delete(f"/api/accounts/{account_id}?confirm=true")
    assert removed.json() == {"deleted": account_id}
    remaining = (await session.execute(select(Account))).scalars().all()
    assert not remaining
    assert secrets.get_secret(secrets.key_for(account_id, "api_key")) is None


async def test_duplicate_label_rejected(app_client, session: AsyncSession, mock_server):
    client, _sm = app_client
    first = await client.post(
        "/api/accounts",
        json={"provider": "openai", "label": "dup", "api_key": "key-ok"},
    )
    assert first.status_code == 201
    second = await client.post(
        "/api/accounts",
        json={"provider": "openai", "label": "dup", "api_key": "key-ok"},
    )
    assert second.status_code == 409


async def test_oauth_gated(app_client):
    client, _sm = app_client
    response = await client.post(
        "/api/accounts",
        json={"provider": "anthropic", "label": "claude-pro", "kind": "oauth_subscription"},
    )
    assert response.status_code == 422
    assert "/api/subscriptions/chatgpt/login" in response.json()["detail"]


async def test_disabled_account_skipped_in_routing(app_client, session: AsyncSession, mock_server):
    client, _sm = app_client
    await seed_account(session, mock_server, "acc-off", "key-ok", 1, state="disabled")
    await seed_account(session, mock_server, "acc-on", "key-ok", 2)
    await session.commit()
    response = await client.post(
        "/v1/chat/completions",
        json={"model": "mock-ok", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert response.status_code == 200
    from sqlalchemy import select as _select

    from aiswap.models import UsageEvent

    event = (await session.execute(_select(UsageEvent))).scalar_one()
    chain = json.loads(event.failover_chain)
    assert "acc-off" not in chain
    assert chain == ["acc-on"]


async def test_no_plaintext_secrets_outside_keyring(app_client, session: AsyncSession, mock_server):
    client, _sm = app_client
    await client.post(
        "/api/accounts",
        json={"provider": "openai", "label": "secret-holder", "api_key": "sk-super-secret-value-xyz"},
    )
    session.expire_all()
    accounts = (await session.execute(select(Account))).scalars().all()
    blob = json.dumps([a.__dict__ for a in accounts], default=str)
    assert "sk-super-secret-value-xyz" not in blob
    assert "api_key" in json.loads(accounts[0].secret_refs)


async def test_pool_references_cleaned_on_account_delete(app_client, session: AsyncSession, mock_server):
    client, _sm = app_client
    account = await seed_account(session, mock_server, "acc-pooled", "key-ok", 1, group="mock-ok")
    await session.commit()
    await client.delete(f"/api/accounts/{account.id}?confirm=true")
    entries = (await session.execute(select(PoolEntry))).scalars().all()
    assert not entries
