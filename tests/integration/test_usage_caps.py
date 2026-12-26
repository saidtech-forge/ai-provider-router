"""Usage ledger aggregates + caps demotion (AC-8/9/21, US4)."""

from __future__ import annotations

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from tests.conftest import TOKEN, seed_account

from aiswap import db as aiswap_db
from aiswap.config import Settings
from aiswap.models import Account, AccountQuota, CatalogEntry, Notification, UsageEvent
from aiswap.proxy.app import create_app
from aiswap.proxy.context import AppState, hash_token


async def test_usage_aggregates_match_ledger(app_client, session: AsyncSession, mock_server):
    client, _sm = app_client
    await seed_account(session, mock_server, "acc-ok", "key-ok", 1)
    await session.commit()
    for _ in range(3):
        await client.post(
            "/v1/chat/completions",
            json={"model": "mock-ok", "messages": [{"role": "user", "content": "hi"}]},
        )
    usage = (await client.get("/api/usage?aggregate=day")).json()
    assert usage["totals"]["requests"] == 3
    assert usage["totals"]["tokens_in"] == 15
    assert usage["totals"]["tokens_out"] == 21
    events = (await client.get("/api/usage/events")).json()["rows"]
    assert len(events) == 3
    assert events[0]["status"] == "ok"


async def test_monthly_cap_demotes_account(app_client, session: AsyncSession, mock_server):
    client, sm = app_client
    account = await seed_account(session, mock_server, "acc-capped", "key-ok", 1)
    # 5 input tokens at $1000 per 1M = 5_000 micro-USD: inside the cap, so the request goes out and costs 12_000
    session.add(AccountQuota(account_id=account.id, kind="monthly_usd", limit_value=9_000, on_breach="disable"))
    session.add(
        CatalogEntry(
            provider="acc-capped", model_id="mock-ok", price_in_micros=1_000_000_000, price_out_micros=1_000_000_000
        )
    )
    await session.commit()
    assert (
        await client.post(
            "/v1/chat/completions",
            json={"model": "mock-ok", "messages": [{"role": "user", "content": "hi"}]},
        )
    ).status_code == 200
    response = await client.post(
        "/v1/chat/completions",
        json={"model": "mock-ok", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert response.status_code == 429  # only account is now cap-disabled → nothing eligible
    async with sm() as fresh:
        refreshed = await fresh.get(Account, account.id)
        assert refreshed.state == "disabled"
        assert "monthly_usd cap" in (refreshed.disabled_reason or "")
        caps_alerts = (
            await fresh.execute(select(Notification).where(Notification.kind == "cap"))
        ).scalars().all()
        assert caps_alerts


async def test_a_request_that_would_pass_a_dollar_cap_is_never_sent(app_client, session: AsyncSession, mock_server):
    """The cap is checked between requests; this check also runs before one, so a huge prompt cannot overshoot."""
    client, sm = app_client
    account = await seed_account(session, mock_server, "acc-capped", "key-ok", 1)
    session.add(AccountQuota(account_id=account.id, kind="daily_usd", limit_value=5_000, on_breach="demote"))
    session.add(CatalogEntry(provider="acc-capped", model_id="mock-ok", price_in_micros=1_000_000_000))
    await session.commit()

    response = await client.post(  # about 8 input tokens at $1000 per 1M = 8_000 micro-USD: more than the 5_000 left
        "/v1/chat/completions",
        json={"model": "mock-ok", "messages": [{"role": "user", "content": "hi"}]},
    )

    assert response.status_code == 502 and "acc-capped: daily_usd cap" in response.json()["error"]["message"]
    assert mock_server.seen == []  # nothing reached the provider
    async with sm() as fresh:
        assert (await fresh.get(Account, account.id)).state == "active"  # a smaller request may still fit
        assert not (await fresh.execute(select(UsageEvent))).scalars().all()


async def test_unknown_cap_kind_is_rejected(app_client, session, mock_server):
    client, _sm = app_client
    account = await seed_account(session, mock_server, "acc-ok", "key-ok", 1)
    await session.commit()
    rejected = await client.put(
        f"/api/caps/{account.id}", json={"kind": "requests", "limit_value": 5, "on_breach": "demote"}
    )
    assert rejected.status_code == 422
    accepted = await client.put(
        f"/api/caps/{account.id}",
        json={"kind": "monthly_usd", "limit_value": 10_000_000, "on_breach": "demote"},
    )
    assert accepted.status_code == 200
    assert [cap["kind"] for cap in (await client.get("/api/caps")).json()] == ["monthly_usd"]


async def test_unknown_stored_cap_kind_is_not_treated_as_spend(app_client, session, mock_server):
    """A kind the gateway does not understand must never act as a monthly dollar cap."""
    client, sm = app_client
    account = await seed_account(session, mock_server, "acc-capped", "key-ok", 1)
    session.add(
        CatalogEntry(provider="acc-capped", model_id="mock-ok", price_in_micros=1000, price_out_micros=1000)
    )
    session.add(AccountQuota(account_id=account.id, kind="requests", limit_value=1, on_breach="disable"))
    await session.commit()
    for _ in range(2):
        response = await client.post(
            "/v1/chat/completions",
            json={"model": "mock-ok", "messages": [{"role": "user", "content": "hi"}]},
        )
        assert response.status_code == 200
    async with sm() as fresh:
        assert (await fresh.get(Account, account.id)).state == "active"


async def test_management_write_during_traffic(engine, mock_server):
    """8 parallel streams while settings/pool writes happen — no lock errors (AC-21)."""
    settings = Settings(
        cooldown_default_s=1,
        timeout_connect_s=2,
        timeout_first_byte_s=2,
        timeout_idle_s=2,
        chain_depth=3,
        proxy_token_hash=hash_token(TOKEN),
    )
    sm = aiswap_db.make_sessionmaker(engine)
    app = create_app(AppState(sm, settings, static_dir=None))
    async with sm() as session:
        account = await seed_account(session, mock_server, "acc-ok", "key-ok", 1)
        second = Account(
            provider="openai",
            label="acc-2",
            kind="api_key",
            state="active",
            base_url_override=mock_server.base_url,
        )
        session.add(second)
        await session.flush()
        second.secret_refs = "{}"  # noqa: S105
        await session.commit()
        second_id = second.id
        account_id = account.id
    transport = httpx.ASGITransport(app=app)

    async def one_stream(i: int) -> str:
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8787") as client:
            client.headers["Authorization"] = f"Bearer {TOKEN}"
            response = await client.post(
                "/v1/chat/completions",
                json={"model": "mock-ok", "messages": [{"role": "user", "content": f"hi {i}"}], "stream": True},
            )
            return response.text

    async def management_writes() -> None:
        import asyncio as _asyncio

        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8787") as client:
            client.headers["Authorization"] = f"Bearer {TOKEN}"
            for _i in range(6):
                for attempt in range(6):
                    put_pool = await client.put(
                        "/api/pools/mock-ok",
                        json={"entries": [{"account_id": account_id, "position": 1, "preferred": True}]},
                    )
                    if put_pool.status_code == 200:
                        break
                    if put_pool.status_code == 409:
                        await _asyncio.sleep(0.05 * (attempt + 1))
                    else:
                        put_pool.raise_for_status()
                cap = await client.put(
                    f"/api/caps/{second_id}",
                    json={"kind": "monthly_usd", "limit_value": 1000000, "on_breach": "demote"},
                )
                assert cap.status_code == 200

    results = await __import__("asyncio").gather(
        *[one_stream(i) for i in range(8)], management_writes(), return_exceptions=True
    )
    errors = [r for r in results if isinstance(r, Exception)]
    assert not errors, errors
    streams = [r for r in results if isinstance(r, str)]
    assert len(streams) == 8
    async with sm() as session:
        events = (await session.execute(select(UsageEvent))).scalars().all()
        locked = [e for e in events if "locked" in (e.status or "")]
        assert not locked
        assert (await session.execute(select(AccountQuota))).scalars().all()


from tests.conftest import seed_account as _seed  # noqa: E402,F401  (fixture re-export helper)
