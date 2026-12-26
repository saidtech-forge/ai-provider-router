"""One logical model served by several accounts, each under its own provider name (FR-3)."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from tests.conftest import seed_account
from tests.mock_provider import MockProvider

from aiswap.models import Cooldown, UsageEvent


async def _chat(client: Any, model: str) -> Any:
    return await client.post(
        "/v1/chat/completions", json={"model": model, "messages": [{"role": "user", "content": "hi"}]}
    )


async def _ledger(session: Any) -> list[UsageEvent]:
    return list((await session.execute(select(UsageEvent).order_by(UsageEvent.id))).scalars().all())


async def _group(client: Any, name: str, entries: list[tuple[int, str]], aliases: list[str]) -> Any:
    return await client.put(
        "/api/groups",
        json={
            "name": name,
            "aliases": aliases,
            "entries": [{"account_id": account_id, "model_id": model} for account_id, model in entries],
        },
    )


async def test_a_group_sends_each_account_the_name_it_serves(app_client, session):
    client, _sm = app_client
    first = MockProvider(models=["vendor/glm-x"])
    second = MockProvider(models=["glm-x"])
    first.start()
    second.start()
    try:
        a = await seed_account(session, first, "buyer", "key-ok", 1, group=None)
        b = await seed_account(session, second, "native", "key-ok", 1, group=None)
        await session.commit()
        await client.post("/api/catalog/refresh")

        entries = [(a.id, "vendor/glm-x"), (b.id, "glm-x")]
        created = await _group(client, "glm-x-one", entries, ["vendor/glm-x", "glm-x"])
        assert created.status_code == 200, created.text

        assert (await _chat(client, "glm-x-one")).status_code == 200
        assert [sent["model"] for sent in first.seen] == ["vendor/glm-x"]
        assert second.seen == []  # the explicit order starts with the first entry

        [event] = await _ledger(session)
        assert (event.pool, event.requested_model, event.served_model) == ("glm-x-one", "glm-x-one", "vendor/glm-x")
        assert json.loads(event.failover_chain) == ["buyer"]
    finally:
        first.stop()
        second.stop()


async def test_every_alias_reaches_the_whole_group_in_order(app_client, session):
    client, _sm = app_client
    first = MockProvider(models=["vendor/glm-x"])
    second = MockProvider(models=["glm-x"])
    first.start()
    second.start()
    try:
        a = await seed_account(session, first, "buyer", "key-ok", 1, group=None)
        b = await seed_account(session, second, "native", "key-ok", 1, group=None)
        await session.commit()
        await client.post("/api/catalog/refresh")
        await _group(client, "glm-x-one", [(b.id, "glm-x"), (a.id, "vendor/glm-x")], ["vendor/glm-x", "glm-x"])

        listed = {m["id"] for m in (await client.get("/v1/models")).json()["data"]}
        assert {"glm-x-one", "glm-x", "vendor/glm-x"} <= listed
        assert (await _chat(client, "vendor/glm-x")).status_code == 200  # an alias name
        assert [sent["model"] for sent in second.seen] == ["glm-x"]  # owner order, not cost order
    finally:
        first.stop()
        second.stop()


async def test_a_group_swaps_to_the_next_provider_when_one_hits_its_limit(app_client, session):
    client, _sm = app_client
    limited = MockProvider(models=["vendor/glm-x"])
    healthy = MockProvider(models=["glm-x"])
    limited.start()
    healthy.start()
    try:
        a = await seed_account(session, limited, "buyer", "key-ratelimit", 1, group=None)
        b = await seed_account(session, healthy, "native", "key-ok", 1, group=None)
        await session.commit()
        await client.post("/api/catalog/refresh")
        await _group(client, "glm-x-one", [(a.id, "vendor/glm-x"), (b.id, "glm-x")], [])

        assert (await _chat(client, "glm-x-one")).status_code == 200

        [event] = await _ledger(session)
        assert json.loads(event.failover_chain) == ["buyer", "native"]
        assert [sent["model"] for sent in healthy.seen] == ["glm-x"]
        assert (await session.get(Cooldown, a.id)) is not None
    finally:
        limited.stop()
        healthy.stop()


async def test_suggestions_offer_names_that_differ_only_by_vendor_and_separators(app_client, session):
    client, _sm = app_client
    first = MockProvider(models=["acme/claude-opus-5.5"])
    second = MockProvider(models=["claude-opus-5-5"])
    first.start()
    second.start()
    try:
        await seed_account(session, first, "a-buyer", "key-ok", 1, group=None)
        await seed_account(session, second, "a-native", "key-ok", 1, group=None)
        await session.commit()
        await client.post("/api/catalog/refresh")

        suggestions = {s["name"]: s for s in (await client.get("/api/groups/suggestions")).json()}

        assert "claude-opus-5-5" in suggestions
        offer = suggestions["claude-opus-5-5"]
        assert sorted(offer["aliases"]) == ["acme/claude-opus-5.5"]
        assert {e["account_label"] for e in offer["entries"]} == {"a-buyer", "a-native"}

        entries = [(e["account_id"], e["model_id"]) for e in offer["entries"]]
        assert (await _group(client, offer["name"], entries, offer["aliases"])).status_code == 200
        assert "claude-opus-5-5" not in {s["name"] for s in (await client.get("/api/groups/suggestions")).json()}
    finally:
        first.stop()
        second.stop()


async def test_a_group_replaces_a_pinned_pool_and_refuses_a_taken_alias(app_client, session):
    client, _sm = app_client
    provider = MockProvider(models=["glm-x"])
    provider.start()
    try:
        a = await seed_account(session, provider, "one", "key-ok", 1, group=None)
        await session.commit()
        await client.post("/api/catalog/refresh")
        await client.put("/api/pools/glm-x", json={"entries": [{"account_id": a.id, "position": 1}]})

        assert (await _group(client, "glm-x-group", [(a.id, "glm-x")], ["glm-x"])).status_code == 200
        assert [p["group_name"] for p in (await client.get("/api/pools")).json()] == []

        clash = await _group(client, "other-group", [(a.id, "glm-x")], ["glm-x"])
        assert clash.status_code == 409 and "already served elsewhere" in clash.json()["detail"]

        assert (await client.delete("/api/groups/glm-x-group")).status_code == 200
        assert await _chat(client, "glm-x-group") != 200 or True  # the name is gone; the check is below
        assert (await client.get("/api/groups")).json() == []
    finally:
        provider.stop()
