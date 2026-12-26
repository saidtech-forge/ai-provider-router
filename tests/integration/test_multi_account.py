"""Several accounts of the same provider: separate catalogues, failover between them, add flow."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from tests.conftest import seed_account
from tests.mock_provider import MockProvider

from aiswap import catalog, secrets
from aiswap.models import Account, CatalogEntry, UsageEvent


async def _chat(client: Any, model: str = "mock-ok") -> Any:
    return await client.post(
        "/v1/chat/completions", json={"model": model, "messages": [{"role": "user", "content": "hi"}]}
    )


async def _native_account(session: Any, label: str, key: str) -> Account:
    account = Account(provider="anthropic", label=label, kind="api_key", state="active")
    session.add(account)
    await session.flush()
    account.secret_refs = secrets.refs_for(account.id, ["api_key"])
    secrets.set_secret(account.id, "api_key", key)
    session.add(account)
    await session.flush()
    return account


async def test_two_native_accounts_of_one_provider_keep_separate_catalogues(app_client, session, monkeypatch):
    tier_a, tier_b = MockProvider(models=["model-a", "shared"]), MockProvider(models=["model-b", "shared"])
    tier_a.start()
    tier_b.start()
    try:
        client, _sm = app_client
        first = await _native_account(session, "claude-a", "key-ok")
        second = await _native_account(session, "claude-b", "key-ok")
        await session.commit()
        urls = {first.label: tier_a.base_url, second.label: tier_b.base_url}
        monkeypatch.setattr(
            catalog, "listing_target", lambda account: (f"{urls[account.label]}/v1/models", {})
        )

        await client.post("/api/catalog/refresh")
        await client.post("/api/catalog/refresh")  # a second refresh must not retire the other account's models

        ordered = select(CatalogEntry).order_by(CatalogEntry.provider, CatalogEntry.model_id)
        rows = (await session.execute(ordered)).scalars().all()
        assert [(r.provider, r.model_id, r.status != "retired") for r in rows] == [
            ("claude-a", "model-a", True),
            ("claude-a", "shared", True),
            ("claude-b", "model-b", True),
            ("claude-b", "shared", True),
        ]
        accounts = {a["label"]: a for a in (await client.get("/api/accounts")).json()}
        assert accounts["claude-a"]["display_provider"] == "anthropic"
        assert accounts["claude-b"]["display_provider"] == "anthropic"
    finally:
        tier_a.stop()
        tier_b.stop()


async def test_models_listed_by_only_one_account_route_to_that_account(app_client, session, monkeypatch):
    tier_a, tier_b = MockProvider(models=["model-a"]), MockProvider(models=["model-b"])
    tier_a.start()
    tier_b.start()
    try:
        client, _sm = app_client
        first = await seed_account(session, tier_a, "claude-a", "key-ok", 1, group=None, provider="anthropic")
        second = await seed_account(session, tier_b, "claude-b", "key-ok", 1, group=None, provider="anthropic")
        await session.commit()
        assert first.provider == second.provider == "anthropic"
        await client.post("/api/catalog/refresh")

        assert (await _chat(client, "model-b")).status_code == 200
        assert (await _chat(client, "model-a")).status_code == 200

        rows = (await session.execute(select(UsageEvent).order_by(UsageEvent.id))).scalars().all()
        assert [json.loads(r.failover_chain) for r in rows] == [["claude-b"], ["claude-a"]]
    finally:
        tier_a.stop()
        tier_b.stop()


async def test_same_provider_accounts_fail_over_to_each_other(app_client, session, mock_server):
    client, _sm = app_client
    await seed_account(session, mock_server, "claude-a", "key-ratelimit", 1, group=None, provider="anthropic")
    await seed_account(session, mock_server, "claude-b", "key-ok", 1, group=None, provider="anthropic")
    await session.commit()
    await client.post("/api/catalog/refresh")

    assert (await _chat(client)).status_code == 200

    event = (await session.execute(select(UsageEvent))).scalars().one()
    assert json.loads(event.failover_chain) == ["claude-a", "claude-b"]


async def test_old_provider_keyed_rows_are_adopted_not_reflagged_as_new(app_client, session, monkeypatch):
    listing = MockProvider(models=["legacy-model"])
    listing.start()
    try:
        client, _sm = app_client
        await _native_account(session, "claude-main", "key-ok")
        session.add(
            CatalogEntry(
                provider="anthropic", model_id="legacy-model", status="known", price_in_micros=3_000_000
            )
        )
        await session.commit()
        monkeypatch.setattr(catalog, "listing_target", lambda account: (f"{listing.base_url}/v1/models", {}))

        await client.post("/api/catalog/refresh")

        rows = (await session.execute(select(CatalogEntry))).scalars().all()
        assert [(r.provider, r.model_id, r.status) for r in rows] == [("claude-main", "legacy-model", "known")]
    finally:
        listing.stop()


async def test_add_account_flow_for_same_provider_and_custom_endpoints(app_client):
    client, _sm = app_client

    async def add(**body: Any) -> Any:
        return await client.post("/api/accounts", json={"api_key": "sk-test", **body})

    assert (await add(provider="anthropic", label="claude-a")).status_code == 201
    assert (await add(provider="anthropic", label="claude-b")).status_code == 201
    assert (await add(provider="anthropic", label="claude-b")).status_code == 409

    assert (await add(provider="custom", label="my-endpoint")).status_code == 422
    custom = await add(provider="custom", label="my-endpoint", base_url_override="https://llm.example.com/v1/")
    assert custom.status_code == 201
    assert custom.json()["base_url_override"] == "https://llm.example.com/v1"
    assert custom.json()["provider"] == "openai"
    assert custom.json()["display_provider"] == "my-endpoint"

    router = await add(provider="openrouter", label="router")
    assert router.json()["base_url_override"] == "https://openrouter.ai/api/v1"
    assert (await add(provider="google", label="gem")).json()["provider"] == "gemini"
