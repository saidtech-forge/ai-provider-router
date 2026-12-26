"""Automatic routing: the caller names a model, the gateway finds the accounts and swaps on limits."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from sqlalchemy import select
from tests.conftest import seed_account
from tests.mock_provider import MockProvider
from typer.testing import CliRunner

from aiswap import cli
from aiswap import db as aiswap_db
from aiswap.api.management import endpoint_for
from aiswap.models import Account, Cooldown, Notification, UsageEvent


async def _chat(client: Any, model: str) -> Any:
    return await client.post(
        "/v1/chat/completions", json={"model": model, "messages": [{"role": "user", "content": "hi"}]}
    )


async def _chains(session: Any) -> list[list[str]]:
    rows = (await session.execute(select(UsageEvent).order_by(UsageEvent.id))).scalars().all()
    return [json.loads(row.failover_chain) for row in rows]


async def test_a_model_is_routed_without_any_pool(app_client, session, mock_server):
    other = MockProvider(models=["only-b"])
    other.start()
    try:
        client, _sm = app_client
        await seed_account(session, mock_server, "acc-a", "key-ok", 1, group=None)
        await seed_account(session, other, "acc-b", "key-ok", 1, group=None)
        await session.commit()
        await client.post("/api/catalog/refresh")

        assert (await _chat(client, "only-b")).status_code == 200
        assert (await _chat(client, "mock-ok")).status_code == 200

        assert await _chains(session) == [["acc-b"], ["acc-a"]]
        assert (await client.get("/api/pools")).json() == []
    finally:
        other.stop()


async def test_an_account_that_was_never_verified_is_not_tried(app_client, session, mock_server):
    client, sm = app_client
    fresh = await seed_account(session, mock_server, "acc-fresh", "key-ok", 1, group=None, state="unverified")
    await seed_account(session, mock_server, "acc-good", "key-ok", 1, group=None)
    await session.commit()
    await client.post("/api/catalog/refresh")

    assert (await _chat(client, "mock-ok")).status_code == 200
    assert await _chains(session) == [["acc-good"]]  # the unverified account was not in the chain at all

    assert (await client.post(f"/api/accounts/{fresh.id}/verify")).json()["ok"] is True

    assert (await _chat(client, "mock-ok")).status_code == 200
    assert (await _chains(session))[1] == ["acc-fresh"]  # verified: it takes its turn, and goes first


async def test_automatic_swap_when_the_first_account_hits_its_limit(app_client, session, mock_server):
    client, _sm = app_client
    await seed_account(session, mock_server, "acc-limited", "key-ratelimit", 1, group=None)
    await seed_account(session, mock_server, "acc-good", "key-ok", 1, group=None)
    await session.commit()
    await client.post("/api/catalog/refresh")

    response = await _chat(client, "mock-ok")

    assert response.status_code == 200
    assert await _chains(session) == [["acc-limited", "acc-good"]]
    assert (await session.execute(select(Cooldown))).scalars().all()
    swaps = (await session.execute(select(Notification).where(Notification.kind == "swap"))).scalars().all()
    assert [swap.title for swap in swaps] == ["mock-ok: acc-limited → acc-good"]


async def test_an_account_that_does_not_list_the_model_is_never_tried(app_client, session, mock_server):
    other = MockProvider(models=["only-b"])
    other.start()
    try:
        client, _sm = app_client
        await seed_account(session, mock_server, "acc-a", "key-ratelimit", 1, group=None)
        await seed_account(session, other, "acc-b", "key-ok", 1, group=None)
        await session.commit()
        await client.post("/api/catalog/refresh")

        response = await _chat(client, "only-b")

        assert response.status_code == 200
        assert await _chains(session) == [["acc-b"]]
        assert not (await session.execute(select(Cooldown))).scalars().all()
    finally:
        other.stop()


async def test_disabled_accounts_are_not_part_of_the_automatic_pool(app_client, session, mock_server):
    client, _sm = app_client
    await seed_account(session, mock_server, "acc-off", "key-ratelimit", 1, group=None, state="disabled")
    await seed_account(session, mock_server, "acc-on", "key-ok", 1, group=None)
    await session.commit()
    await client.post("/api/catalog/refresh")

    assert (await _chat(client, "mock-ok")).status_code == 200
    assert await _chains(session) == [["acc-on"]]


async def test_an_account_with_no_catalogue_is_still_tried(app_client, session, mock_server):
    client, _sm = app_client
    await seed_account(session, mock_server, "acc-a", "key-ok", 1, group=None)
    await session.commit()

    assert (await _chat(client, "anything-goes")).status_code == 200

    missing = await _chat(client, "missing-model")
    assert missing.status_code == 404
    assert missing.json()["error"]["code"] == "model_not_found"
    assert not (await session.execute(select(Cooldown))).scalars().all()
    assert (await _chat(client, "still-fine")).status_code == 200
    anthropic = await client.post(
        "/v1/messages",
        json={"model": "missing-model", "max_tokens": 5, "messages": [{"role": "user", "content": "hi"}]},
    )
    assert anthropic.status_code == 404
    assert anthropic.json()["error"]["type"] == "not_found_error"


async def test_a_model_nobody_lists_is_404_without_calling_a_provider(app_client, session, mock_server):
    client, _sm = app_client
    await seed_account(session, mock_server, "acc-a", "key-ok", 1, group=None)
    await session.commit()
    await client.post("/api/catalog/refresh")

    response = await _chat(client, "not-listed")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "model_not_found"
    assert await _chains(session) == []


async def test_models_endpoint_lists_exactly_the_routable_ids(app_client, session, mock_server):
    other = MockProvider(models=["only-b"])
    other.start()
    try:
        client, _sm = app_client
        await seed_account(session, mock_server, "acc-a", "key-ok", 1, group=None)
        await seed_account(session, other, "acc-b", "key-ok", 1, group=None)
        await session.commit()
        await client.post("/api/catalog/refresh")

        body = (await client.get("/v1/models")).json()

        ids = [model["id"] for model in body["data"]]
        assert ids == ["mock-ok", "only-b"]
        assert all(model["type"] == "model" and model["display_name"] for model in body["data"])
        for model_id in ids:
            assert (await _chat(client, model_id)).status_code == 200
    finally:
        other.stop()


async def test_a_pinned_pool_overrides_the_automatic_order(app_client, session, mock_server):
    client, _sm = app_client
    first = await seed_account(session, mock_server, "acc-a", "key-ok", 1, group=None)
    second = await seed_account(session, mock_server, "acc-b", "key-ok", 1, group=None)
    await session.commit()
    await client.post("/api/catalog/refresh")

    pinned = await client.put(
        "/api/pools/mock-ok",
        json={
            "entries": [
                {"account_id": second.id, "position": 1, "preferred": True},
                {"account_id": first.id, "position": 2, "preferred": False},
            ]
        },
    )
    assert pinned.status_code == 200
    assert (await _chat(client, "mock-ok")).status_code == 200

    assert (await client.delete("/api/pools/mock-ok")).status_code == 200
    assert (await _chat(client, "mock-ok")).status_code == 200

    assert await _chains(session) == [["acc-b"], ["acc-a"]]


async def test_automatic_order_puts_flat_rate_first_then_the_cheapest_price(app_client, session, mock_server):
    from aiswap.models import Account, CatalogEntry

    client, _sm = app_client
    pricey = await seed_account(session, mock_server, "pricey-api", "key-ok", 1, group=None)
    cheap = await seed_account(session, mock_server, "cheap-api", "key-ok", 1, group=None)
    unknown = await seed_account(session, mock_server, "unknown-price", "key-ok", 1, group=None)
    for remote in (pricey, cheap, unknown):  # mock servers run on 127.0.0.1; these stand for remote APIs
        remote.base_url_override = f"https://{remote.label}.example.com/v1"
    plan = Account(provider="claude-cli", label="max-plan", kind="oauth_subscription", state="active", secret_refs="{}")  # noqa: S106
    session.add(plan)
    await session.flush()
    for key, price in (("pricey-api", 5_000_000), ("cheap-api", 100_000), ("unknown-price", None), ("max-plan", None)):
        session.add(CatalogEntry(provider=key, model_id="mock-ok", status="known", price_in_micros=price))
    await session.commit()

    from aiswap import router

    order = [e.account_id for e in await router.auto_pool(session, "mock-ok")]

    assert order == [plan.id, cheap.id, pricey.id, unknown.id]


async def test_a_server_on_this_pc_counts_as_free(app_client, session, mock_server):
    client, _sm = app_client
    paid = await seed_account(session, mock_server, "paid", "key-ok", 1, group=None)
    local = await seed_account(session, mock_server, "local", "key-ok", 1, group=None)
    paid.base_url_override = "https://api.example.com/v1"
    local.base_url_override = mock_server.base_url.replace("127.0.0.1", "localhost")
    await session.commit()

    from aiswap import router

    order = [e.account_id for e in await router.auto_pool(session, "mock-ok")]

    assert order[0] == local.id and paid.id in order

def test_the_cli_verify_command_activates_an_account_and_leaves_an_uncheckable_one(tmp_path, monkeypatch, mock_server):
    engine = aiswap_db.create_db(tmp_path / "cli.db")
    sm = aiswap_db.make_sessionmaker(engine)

    async def seed() -> tuple[int, int]:
        await aiswap_db.init_db(engine)
        async with sm() as session:
            good = await seed_account(session, mock_server, "acc", "key-ok", 1, group=None, state="unverified")
            unknown = Account(provider="nobody", label="unknown", kind="api_key", state="unverified")
            session.add(unknown)
            await session.commit()
        await engine.dispose()
        return good.id, unknown.id

    async def states() -> list[str]:
        async with sm() as session:
            rows = (await session.execute(select(Account).order_by(Account.id))).scalars().all()
        await engine.dispose()
        return [row.state for row in rows]

    good_id, unknown_id = asyncio.run(seed())
    monkeypatch.setattr(cli, "_sessionmaker", lambda: sm)
    runner = CliRunner()

    for account_id in (good_id, unknown_id):
        assert runner.invoke(cli.app, ["accounts", "verify", str(account_id)]).exit_code == 0
    assert runner.invoke(cli.app, ["accounts", "verify", "999"]).exit_code == 1
    assert asyncio.run(states()) == ["active", "unverified"]


async def test_disable_then_enable_does_not_skip_verification(app_client, session, mock_server):
    client, _sm = app_client
    account = await seed_account(session, mock_server, "acc", "key-ok", 1, group=None, state="unverified")
    account.provider, account.base_url_override = "nobody", None  # nothing to check it against
    await session.commit()

    await client.patch(f"/api/accounts/{account.id}", json={"enabled": False})
    enabled = await client.patch(f"/api/accounts/{account.id}", json={"enabled": True})

    assert enabled.json()["state"] == "unverified"


async def test_models_of_an_unverified_account_are_not_advertised(app_client, session, mock_server):
    client, _sm = app_client
    account = await seed_account(session, mock_server, "acc", "key-ok", 1, group=None, state="unverified")
    await session.commit()
    await client.post("/api/catalog/refresh")
    assert (await client.get("/v1/models")).json()["data"] == []

    await client.post(f"/api/accounts/{account.id}/verify")

    assert "mock-ok" in [m["id"] for m in (await client.get("/v1/models")).json()["data"]]


def test_a_preset_provider_typed_without_a_url_gets_one():
    provider, url = endpoint_for("openrouter", None)
    assert provider == "openai" and url
    assert endpoint_for("anthropic", None) == ("anthropic", None)
    assert endpoint_for("google", None) == ("gemini", None)


async def test_a_pool_of_unverified_accounts_asks_for_verification_not_a_retry(app_client, session, mock_server):
    client, _sm = app_client
    await seed_account(session, mock_server, "acc", "key-ok", 1, state="unverified")
    await session.commit()

    response = await _chat(client, "mock-ok")

    assert response.status_code == 404 and "aiswap accounts verify" in response.json()["error"]["message"]


async def test_a_check_does_not_re_enable_a_disabled_account(app_client, session, mock_server):
    client, _sm = app_client
    account = await seed_account(session, mock_server, "acc", "key-ok", 1, group=None, state="disabled")
    await session.commit()

    assert (await client.post(f"/api/accounts/{account.id}/verify")).json()["ok"] is True

    assert [a["state"] for a in (await client.get("/api/accounts")).json()] == ["disabled"]


async def test_a_pool_with_a_capped_account_still_says_retry(app_client, session, mock_server):
    client, _sm = app_client
    await seed_account(session, mock_server, "acc-new", "key-ok", 1, state="unverified")
    capped = await seed_account(session, mock_server, "acc-capped", "key-ok", 2, state="disabled")
    capped.disabled_reason = "daily_requests cap reached"
    await session.commit()

    assert (await _chat(client, "mock-ok")).status_code == 429


async def test_enabling_after_the_terms_are_acknowledged_checks_the_account(app_client, session, mock_server):
    client, _sm = app_client
    account = await seed_account(session, mock_server, "acc", "key-ok", 1, group=None, state="unsupported")
    await session.commit()

    enabled = await client.patch(f"/api/accounts/{account.id}", json={"tos_ack": True, "enabled": True})

    assert enabled.json()["state"] == "active"


async def test_a_failed_stream_says_why(app_client, session, mock_server):
    client, _sm = app_client
    await seed_account(session, mock_server, "acc-limited", "key-ratelimit", 1)
    await session.commit()

    response = await client.post(
        "/v1/chat/completions",
        json={"model": "mock-ok", "stream": True, "messages": [{"role": "user", "content": "hi"}]},
    )

    assert "acc-limited: " in response.text and "no eligible account" not in response.text

