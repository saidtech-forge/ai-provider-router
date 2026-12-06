"""Settings API uses the nested `timeouts` shape the dashboard renders (it crashed without it)."""

from __future__ import annotations


async def test_settings_expose_nested_timeouts(app_client):
    client, _sm = app_client
    body = (await client.get("/api/settings")).json()
    assert body["timeouts"] == {"connect_s": 2, "first_byte_s": 1, "idle_s": 1}
    assert body["chain_depth"] == 3


async def test_settings_patch_accepts_nested_timeouts(app_client):
    client, _sm = app_client
    response = await client.patch(
        "/api/settings",
        json={"timeouts": {"connect_s": 7, "first_byte_s": 8, "idle_s": 9}, "chain_depth": 4},
    )
    assert response.status_code == 200
    assert response.json()["timeouts"] == {"connect_s": 7, "first_byte_s": 8, "idle_s": 9}
    assert response.json()["chain_depth"] == 4
    assert (await client.get("/api/settings")).json()["timeouts"]["idle_s"] == 9


async def test_settings_patch_rejects_unknown_keys(app_client):
    client, _sm = app_client
    response = await client.patch("/api/settings", json={"not_a_setting": 1})
    assert response.status_code == 422
