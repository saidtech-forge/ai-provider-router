"""Balance recovery, request-count caps, and prices (cost + spend caps)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from tests.conftest import seed_account
from tests.mock_provider import MockProvider

from aiswap import cooldown as cooldown_mod
from aiswap import ledger
from aiswap import router as pool_router
from aiswap.engine import is_billing_error
from aiswap.models import Account, AccountQuota, CatalogEntry, Cooldown, Notification, UsageEvent


async def _chat(client: Any, model: str = "mock-ok") -> Any:
    return await client.post(
        "/v1/chat/completions", json={"model": model, "messages": [{"role": "user", "content": "hi"}]}
    )


def _priced(model: str, usd_in: float, usd_out: float) -> dict[str, Any]:
    cost = {"text": {"input": {"price": usd_in}, "output": {"price": usd_out}}}
    return {"id": model, "object": "model", "cost": cost}


def test_billing_errors_are_recognised_across_providers():
    zai = Exception(
        '{"error":{"code":"1113","message":"Insufficient balance or no resource package. Please recharge."}}'
    )
    anthropic = Exception("Your credit balance is too low to access the Anthropic API")
    openai = Exception("You exceeded your current quota, please check your plan and billing details")
    assert all(is_billing_error(exc) for exc in (zai, anthropic, openai))
    assert not is_billing_error(Exception("Rate limit reached for requests per minute"))
    assert not is_billing_error(Exception("The model does not exist"))


async def test_account_without_balance_rests_then_comes_back(app_client, session, mock_server):
    client, sm = app_client
    broke = await seed_account(session, mock_server, "acc-broke", "key-nobalance", 1, group=None)
    await seed_account(session, mock_server, "acc-good", "key-ok", 1, group=None)
    await session.commit()
    await client.post("/api/catalog/refresh")

    assert (await _chat(client)).status_code == 200

    async with sm() as fresh:
        cooldown = await fresh.get(Cooldown, broke.id)
        assert cooldown is not None
        assert cooldown.reason == "quota"
        assert cooldown.duration_s >= cooldown_mod.BILLING_COOLDOWN_S
        titles = (await fresh.execute(select(Notification.title))).scalars().all()
        assert "acc-broke: limit reached" in titles
    accounts = {a["label"]: a for a in (await client.get("/api/accounts")).json()}
    assert accounts["acc-broke"]["state"] == "cooling"
    assert accounts["acc-broke"]["cooldown_reason"] == "quota"
    assert accounts["acc-broke"]["cooldown_remaining_s"] > 1000
    assert accounts["acc-good"]["cooldown_reason"] is None
    until = datetime.fromisoformat(accounts["acc-broke"]["cooldown_until"])
    expected = datetime.now(UTC) + timedelta(seconds=accounts["acc-broke"]["cooldown_remaining_s"])
    assert abs((until - expected).total_seconds()) < 5
    assert accounts["acc-good"]["cooldown_until"] is None
    status_cooldowns = (await client.get("/api/status")).json()["cooldowns"]
    assert status_cooldowns[0]["until"] is not None

    # while it rests it is not attempted again
    assert (await _chat(client)).status_code == 200
    async with sm() as fresh:
        rows = (await fresh.execute(select(UsageEvent).order_by(UsageEvent.id))).scalars().all()
        assert json.loads(rows[-1].failover_chain) == ["acc-good"]

    # the rest period ends by itself and the account is available again
    async with sm() as fresh:
        row = await fresh.get(Cooldown, broke.id)
        row.started_mono -= cooldown_mod.BILLING_COOLDOWN_S + 1
        await fresh.commit()
    assert (await _chat(client)).status_code == 200
    async with sm() as fresh:
        rows = (await fresh.execute(select(UsageEvent).order_by(UsageEvent.id))).scalars().all()
        assert json.loads(rows[-1].failover_chain)[0] == "acc-broke"


async def test_request_count_caps_are_accepted_and_enforced(app_client, session, mock_server):
    client, sm = app_client
    capped = await seed_account(session, mock_server, "acc-capped", "key-ok", 1, group=None)
    await session.commit()
    for kind in ("daily_requests", "monthly_requests"):
        accepted = await client.put(
            f"/api/caps/{capped.id}", json={"kind": kind, "limit_value": 2, "on_breach": "disable"}
        )
        assert accepted.status_code == 200

    assert (await _chat(client)).status_code == 200
    assert (await _chat(client)).status_code == 200
    blocked = await _chat(client)

    assert blocked.status_code == 429
    async with sm() as fresh:
        account = await fresh.get(Account, capped.id)
        assert account.state == "disabled"
        assert account.disabled_reason.endswith("cap reached")


async def test_capped_account_returns_when_the_window_rolls_over(app_client, session, mock_server):
    client, sm = app_client
    capped = await seed_account(session, mock_server, "acc-capped", "key-ok", 1, group=None)
    session.add(AccountQuota(account_id=capped.id, kind="daily_requests", limit_value=1, on_breach="disable"))
    await session.commit()
    assert (await _chat(client)).status_code == 200
    assert (await _chat(client)).status_code == 429

    async with sm() as fresh:
        assert await pool_router.recover_capped(fresh) == []  # same day: still capped
        yesterday = (datetime.now(UTC) - timedelta(days=1)).isoformat()
        for event in (await fresh.execute(select(UsageEvent))).scalars().all():
            event.ts = yesterday
        await fresh.commit()
    async with sm() as fresh:
        assert await pool_router.recover_capped(fresh) == ["acc-capped"]
        await fresh.commit()
    assert (await _chat(client)).status_code == 200


async def test_manually_disabled_account_is_never_auto_enabled(app_client, session, mock_server):
    client, sm = app_client
    account = await seed_account(session, mock_server, "acc-off", "key-ok", 1, group=None)
    await session.commit()
    assert (await client.patch(f"/api/accounts/{account.id}", json={"enabled": False})).status_code == 200
    async with sm() as fresh:
        assert await pool_router.recover_capped(fresh) == []
        assert (await fresh.get(Account, account.id)).state == "disabled"


def test_cost_uses_micro_usd_per_million_tokens():
    prices = ledger.Prices(tokens_in=120_000, tokens_out=480_000, cache_read=2_400)  # $0.12 / $0.48 / $0.0024 per 1M
    assert ledger.compute_cost_micros(prices, 1000, 1000) == 600  # $0.0006
    assert ledger.compute_cost_micros(ledger.Prices(), 5000, 5000) == 0


def test_cached_input_is_charged_once_at_its_own_price():
    """Providers report input with the cached part included; it must not be charged twice."""
    prices = ledger.Prices(tokens_in=3_000_000, tokens_out=15_000_000, cache_read=300_000, cache_write=3_750_000)
    # 10,000 input of which 8,000 read from cache and 1,000 written to it; 100 output
    cost = ledger.compute_cost_micros(prices, 10_000, 100, cache_read=8_000, cache_write=1_000)
    assert cost == 3_000 + 1_500 + 2_400 + 3_750  # 1,000 uncached + output + cache read + cache write
    no_cache_price = ledger.Prices(tokens_in=1_000_000, tokens_out=0, cache_read=None, cache_write=None)
    assert ledger.compute_cost_micros(no_cache_price, 1_000, 0, cache_read=600) == 1_000  # read at input price


async def test_prices_come_from_the_providers_own_listing(app_client, session):
    listing = MockProvider(
        models=[
            {
                "id": "priced-model",
                "object": "model",
                "name": "Priced Model",
                "cost": {"text": {"input": {"price": 0.56, "cache": {"read": 0.104}}, "output": {"price": 1.76}}},
            },
            {"id": "free-model", "object": "model", "cost": {"text": {"input": {"price": 0}, "output": {"price": 0}}}},
            {"id": "no-price-model-xyz", "object": "model"},
        ]
    )
    listing.start()
    try:
        client, _sm = app_client
        await seed_account(session, listing, "acc-priced", "key-ok", 1, group=None)
        await session.commit()
        await client.post("/api/catalog/refresh")

        rows = {e["model_id"]: e for e in (await client.get("/api/catalog")).json()}
        assert rows["priced-model"]["price_in_micros"] == 560_000
        assert rows["priced-model"]["price_out_micros"] == 1_760_000
        assert rows["priced-model"]["display_name"] == "Priced Model"
        assert rows["free-model"]["price_in_micros"] == 0
        assert rows["no-price-model-xyz"]["price_in_micros"] is None

        entry = await session.get(CatalogEntry, ("acc-priced", "priced-model"))
        assert entry.cache_read_price_micros == 104_000
    finally:
        listing.stop()


async def test_prices_fall_back_to_the_litellm_table(app_client, session, mock_server):
    client, _sm = app_client
    listing = MockProvider(models=["glm-4.6"])
    listing.start()
    try:
        account = await seed_account(session, listing, "zai", "key-ok", 1, group=None)
        await session.commit()
        await client.post("/api/catalog/refresh")
        entry = await session.get(CatalogEntry, (account.label, "glm-4.6"))
        assert entry.price_in_micros == 600_000
        assert entry.price_out_micros == 2_200_000
    finally:
        listing.stop()


async def test_real_cost_is_recorded_and_an_unpriced_model_counts_at_the_dearest_price(app_client, session):
    listing = MockProvider(models=[_priced("mock-ok", 1000, 2000), {"id": "mock-unpriced", "object": "model"}])
    listing.start()
    try:
        client, _sm = app_client
        await seed_account(session, listing, "acc-priced", "key-ok", 1, group=None)
        await session.commit()
        await client.post("/api/catalog/refresh")

        assert (await _chat(client, "mock-ok")).status_code == 200
        assert (await _chat(client, "mock-unpriced")).status_code == 200

        usage = (await client.get("/api/usage")).json()
        # 5 in + 7 out tokens at $1000 / $2000 per 1M tokens = 5_000 + 14_000 micro-USD, for each model:
        # the unpriced one is counted at the account's dearest known price, so a spend cap still sees it
        assert usage["totals"]["cost_micros"] == 38_000
        assert usage["unpriced_models"] == ["mock-unpriced"]
        rows = (await client.get("/api/usage/events")).json()["rows"]
        unpriced = next(row for row in rows if row["requested_model"] == "mock-unpriced")
        assert unpriced["estimated"] is True and unpriced["cost_micros"] == 19_000
    finally:
        listing.stop()


async def test_an_unpriced_model_on_a_flat_plan_still_costs_nothing(app_client, session, mock_server):
    client, _sm = app_client
    account = await seed_account(session, mock_server, "acc-plan", "key-ok", 1, group=None)
    account.kind = "oauth_subscription"  # a flat plan's models carry no per-token price
    session.add(CatalogEntry(provider="acc-plan", model_id="mock-ok", price_in_micros=None, price_out_micros=None))
    await session.commit()

    assert (await _chat(client)).status_code == 200

    events = (await session.execute(select(UsageEvent))).scalars().all()
    assert [event.cost_micros for event in events] == [0] and events[0].estimated is False


async def test_spend_cap_triggers_on_real_cost(app_client, session):
    listing = MockProvider(models=[_priced("mock-ok", 1000, 2000)])
    listing.start()
    try:
        client, sm = app_client
        account = await seed_account(session, listing, "acc-spend", "key-ok", 1, group=None)
        session.add(AccountQuota(account_id=account.id, kind="daily_usd", limit_value=15_000, on_breach="disable"))
        await session.commit()
        await client.post("/api/catalog/refresh")

        assert (await _chat(client)).status_code == 200  # costs 19_000 micro-USD, over the 15_000 cap
        assert (await _chat(client)).status_code == 429
        async with sm() as fresh:
            assert (await fresh.get(Account, account.id)).state == "disabled"
    finally:
        listing.stop()
