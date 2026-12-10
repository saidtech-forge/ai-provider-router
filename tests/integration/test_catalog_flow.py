"""Catalog: one model list per account, native listings, mapping a model to a pool (AC-11, US5)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from tests.conftest import seed_account
from tests.mock_provider import MockProvider

from aiswap import catalog, secrets
from aiswap.models import Account, CatalogEntry, CatalogSync


async def _refresh(client: Any) -> dict[str, dict[str, Any]]:
    results = (await client.post("/api/catalog/refresh")).json()["results"]
    return {result["provider"]: result for result in results}


def _statuses(rows: list[CatalogEntry]) -> dict[tuple[str, str], str]:
    return {(row.provider, row.model_id): row.status for row in rows}


async def test_accounts_sharing_a_protocol_keep_separate_lists(app_client, session, mock_server):
    """Two OpenAI-compatible accounts must not overwrite or retire each other's models."""
    other = MockProvider(models=["only-b", "also-c"])
    other.start()
    try:
        client, _sm = app_client
        session.add(CatalogEntry(provider="openai", model_id="legacy-merged-row", status="known"))
        session.add(CatalogSync(provider="openai", result="ok", detail="pre-fix"))
        await seed_account(session, mock_server, "acc-a", "key-ok", 1, group="mock-ok")
        await seed_account(session, other, "acc-b1", "key-ok", 1, group=None)
        await seed_account(session, other, "acc-b2", "key-ok", 1, group=None)
        await session.commit()

        results = await _refresh(client)

        assert {key: value["result"] for key, value in results.items()} == {
            "acc-a": "ok",
            "acc-b1": "ok",
            "acc-b2": "ok",
        }
        rows = (await session.execute(select(CatalogEntry))).scalars().all()
        assert _statuses(rows) == {
            ("acc-a", "mock-ok"): "known",
            ("acc-b1", "only-b"): "new",
            ("acc-b1", "also-c"): "new",
            ("acc-b2", "only-b"): "new",
            ("acc-b2", "also-c"): "new",
        }
        assert not (await session.execute(select(CatalogSync).where(CatalogSync.provider == "openai"))).scalars().all()
    finally:
        other.stop()


async def test_mapping_a_model_creates_one_pool_from_every_account_that_lists_it(app_client, session, mock_server):
    other = MockProvider(models=["only-b", "also-c"])
    other.start()
    try:
        client, _sm = app_client
        await seed_account(session, mock_server, "acc-a", "key-ok", 1, group="mock-ok")
        await seed_account(session, other, "acc-b1", "key-ok", 1, group=None)
        await seed_account(session, other, "acc-b2", "key-ok", 1, group=None)
        await session.commit()
        await client.post("/api/catalog/refresh")

        created = await client.post("/api/pools/from-model", json={"model_id": "only-b"})
        assert created.status_code == 201
        assert created.json() == {"group": "only-b", "entries": 2}

        pools = {pool["group_name"]: pool for pool in (await client.get("/api/pools")).json()}
        assert sorted(entry["label"] for entry in pools["only-b"]["entries"]) == ["acc-b1", "acc-b2"]
        assert sorted(entry["display_provider"] for entry in pools["only-b"]["entries"]) == ["acc-b1", "acc-b2"]
        assert pools["only-b"]["suggestions"] == [{"model_id": "also-c", "providers": ["acc-b1", "acc-b2"]}]
        assert pools["mock-ok"]["suggestions"] == []

        rows = (await session.execute(select(CatalogEntry))).scalars().all()
        assert _statuses(rows)[("acc-b1", "only-b")] == "known"
        assert _statuses(rows)[("acc-b1", "also-c")] == "new"

        repeated = await client.post("/api/pools/from-model", json={"model_id": "only-b"})
        assert repeated.status_code == 409
        unknown = await client.post("/api/pools/from-model", json={"model_id": "not-listed"})
        assert unknown.status_code == 404
    finally:
        other.stop()


async def test_native_provider_accounts_list_models_and_verify(app_client, session, mock_server, monkeypatch):
    monkeypatch.setitem(catalog.NATIVE_MODELS["anthropic"], "url", f"{mock_server.base_url}/v1/models")
    client, _sm = app_client
    account = Account(provider="anthropic", label="claude-main", kind="api_key", state="unverified")
    session.add(account)
    await session.flush()
    account.secret_refs = secrets.refs_for(account.id, ["api_key"])
    secrets.set_secret(account.id, "api_key", "key-ok")
    await session.commit()

    results = await _refresh(client)

    assert results["claude-main"] == {
        "provider": "claude-main",
        "result": "ok",
        "new": 1,
        "detail": "1 model",
    }
    rows = (await session.execute(select(CatalogEntry))).scalars().all()
    assert [(row.provider, row.model_id) for row in rows] == [("claude-main", "mock-ok")]
    assert (await client.post(f"/api/accounts/{account.id}/verify")).json() == {"ok": True, "detail": "HTTP 200"}


async def test_provider_without_a_listing_reports_an_error(app_client, session):
    client, _sm = app_client
    session.add(Account(provider="unlisted-provider", label="native-account", kind="api_key", state="active"))
    await session.commit()
    results = await _refresh(client)
    assert results["native-account"]["result"] == "error"
    assert "no model listing" in results["native-account"]["detail"]


async def test_refresh_connection_failure_is_recorded(session):
    session.add(
        Account(
            provider="openai",
            label="dead-endpoint",
            kind="api_key",
            state="active",
            base_url_override="http://127.0.0.1:1",
        )
    )
    await session.commit()
    results = await catalog.refresh_all(session)
    assert results[0]["provider"] == "dead-endpoint"
    assert results[0]["result"] == "error"
    syncs = (await session.execute(select(CatalogSync))).scalars().all()
    assert [sync.result for sync in syncs] == ["error"]


def test_gemini_listing_shape_is_parsed():
    payload = {"models": [{"name": "models/gemini-x", "displayName": "Gemini X"}]}
    assert catalog._parse_model_ids(payload) == [("gemini-x", "Gemini X")]
    openai_shape = {"data": [{"id": "gpt-x", "display_name": "GPT X"}]}
    assert catalog._parse_model_ids(openai_shape) == [("gpt-x", "GPT X")]


async def test_pool_rejects_a_non_integer_account_id(app_client, session, mock_server):
    client, _sm = app_client
    await seed_account(session, mock_server, "acc-a", "key-ok", 1)
    await session.commit()
    response = await client.put(
        "/api/pools/mock-ok", json={"entries": [{"account_id": "suggested:openai:glm", "position": 1}]}
    )
    assert response.status_code == 422


async def test_a_management_write_is_not_blocked_by_a_running_refresh(engine, monkeypatch):
    import asyncio
    import time

    from sqlalchemy import text
    from tests.mock_provider import MockProvider

    from aiswap import catalog
    from aiswap import db as aiswap_db
    from aiswap.models import Account

    provider = MockProvider(models=["mock-ok"])
    provider.start()
    sm = aiswap_db.make_sessionmaker(engine)

    async def prepare() -> None:
        async with sm() as session:
            for label in ("first", "second"):
                session.add(
                    Account(provider="openai", label=label, kind="api_key", state="active",
                            base_url_override=provider.base_url)
                )
            await session.commit()

    await prepare()
    real = catalog.refresh_account

    async def slow_second(session, account):
        if account.label == "second":
            await asyncio.sleep(1.0)  # the provider call, before anything is written
        return await real(session, account)

    monkeypatch.setattr(catalog, "refresh_account", slow_second)
    try:
        async with sm() as refreshing:
            task = asyncio.create_task(catalog.refresh_all(refreshing))
            await asyncio.sleep(0.4)  # inside the second account's provider call
            started = time.monotonic()
            async with sm() as writer:
                await writer.execute(text("PRAGMA busy_timeout=200"))
                await writer.execute(text("CREATE TABLE IF NOT EXISTS probe (x INTEGER)"))
                await writer.execute(text("INSERT INTO probe VALUES (1)"))
                await writer.commit()
            elapsed = time.monotonic() - started
            await task
        assert elapsed < 0.8  # before: blocked on the refresh's open transaction until it finished
    finally:
        provider.stop()
