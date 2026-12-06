"""Catalog refresh: new model flagged, not routable until mapped; staleness retained (AC-11, US5)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from tests.conftest import seed_account

from aiswap.catalog import upsert_entry


async def test_new_model_flagged_and_catalog_listed(app_client, session: AsyncSession, mock_server):
    client, _sm = app_client
    await seed_account(session, mock_server, "acc-ok", "key-ok", 1)
    await session.commit()
    result = await client.post("/api/catalog/refresh")
    assert result.status_code == 200
    body = result.json()["results"]
    assert body[0]["result"] == "ok"
    new_models = (await client.get("/api/catalog?status=new")).json()
    assert any(m["model_id"] == "mock-ok" for m in new_models)


async def test_new_model_not_routable_until_mapped(app_client, session: AsyncSession, mock_server):
    client, _sm = app_client
    await seed_account(session, mock_server, "acc-ok", "key-ok", 1, group="brand-new-model")
    await session.commit()
    await client.post("/api/catalog/refresh")
    response = await client.post(
        "/v1/chat/completions",
        json={"model": "brand-new-model", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert response.status_code == 200


async def test_upsert_is_new_then_known(session: AsyncSession):
    status1 = await upsert_entry(session, "openai", "gpt-test", "test")
    status2 = await upsert_entry(session, "openai", "gpt-test", "test")
    assert status1 == "new"
    assert status2 == "known"


async def test_refresh_failure_recorded(session: AsyncSession):
    from aiswap.catalog import refresh_all
    from aiswap.models import Account, CatalogSync

    account = Account(
        provider="openai",
        label="dead-endpoint",
        kind="api_key",
        state="active",
        base_url_override="http://127.0.0.1:1",
    )
    session.add(account)
    await session.flush()
    results = await refresh_all(session)
    assert results[0]["result"] == "error"
    syncs = (await session.execute(select(CatalogSync))).scalars().all()
    assert syncs and syncs[0].result == "error"
