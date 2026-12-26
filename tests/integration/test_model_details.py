"""Model capabilities (thinking, tools, vision…), limits and descriptions, from listings and LiteLLM."""

from __future__ import annotations

import json

import aiosqlite
from tests.conftest import seed_account
from tests.mock_provider import MockProvider

from aiswap import catalog
from aiswap import db as aiswap_db


def test_opencode_listing_shape():
    details = catalog.listed_details(
        {
            "id": "claude-sonnet-5-5",
            "description": "Fast Claude model for everyday coding, agents, and knowledge work",
            "capabilities": {"tools": {"supported": True}, "reasoning": {"supported": True, "effort": ["low"]}},
            "modalities": {"input": ["text", "image/png", "application/pdf"], "output": ["text"]},
            "limit": {"context": 1_000_000, "output": 128_000},
        }
    )
    assert details["capabilities"] == {"tools", "reasoning", "vision", "pdf"}
    assert (details["context_window"], details["max_output"]) == (1_000_000, 128_000)
    assert details["description"].startswith("Fast Claude model")


def test_anthropic_listing_shape():
    details = catalog.listed_details(
        {
            "id": "claude-opus-5-5",
            "capabilities": {
                "thinking": {"supported": True},
                "effort": {"supported": True},
                "image_input": {"supported": True},
                "pdf_input": {"supported": True},
                "structured_outputs": {"supported": True},
                "batch": {"supported": True},
            },
            "max_input_tokens": 1_000_000,
            "max_tokens": 128_000,
        }
    )
    assert details["capabilities"] == {"reasoning", "vision", "pdf", "structured"}
    assert details["context_window"] == 1_000_000


def test_gemini_and_openrouter_listing_shapes():
    gemini = catalog.listed_details(
        {"name": "models/gemini-x", "thinking": True, "inputTokenLimit": 1_048_576, "outputTokenLimit": 65_536}
    )
    assert gemini["capabilities"] == {"reasoning"} and gemini["max_output"] == 65_536
    router = catalog.listed_details(
        {
            "id": "google/gemma-4-31b-it:free",
            "supported_parameters": ["tools", "reasoning", "response_format"],
            "architecture": {"input_modalities": ["text", "image"]},
            "context_length": 131_072,
            "top_provider": {"max_completion_tokens": 8192},
            "description": "Gemma 4",
        }
    )
    assert router["capabilities"] == {"tools", "reasoning", "structured", "vision"}
    assert (router["context_window"], router["max_output"]) == (131_072, 8192)


def test_a_model_listing_nothing_stays_empty_and_the_listing_wins_over_the_table():
    assert catalog.listed_details({"id": "x"})["capabilities"] == set()
    merged = catalog.merge_details(
        {"capabilities": {"vision"}, "context_window": 50, "max_output": None, "description": "d"},
        {"capabilities": {"tools"}, "context_window": 99, "max_output": 7, "description": ""},
    )
    assert json.loads(merged["capabilities"]) == ["tools", "vision"]
    assert (merged["context_window"], merged["max_output"], merged["description"]) == (50, 7, "d")


async def test_catalog_api_returns_details_from_the_listing_and_from_litellm(app_client, session):
    listing = MockProvider(
        models=[
            {
                "id": "listed-model",
                "object": "model",
                "description": "Good at code",
                "capabilities": {"tools": {"supported": True}, "reasoning": {"supported": True}},
                "limit": {"context": 200_000, "output": 32_000},
            },
            "glm-4.6",
            "plain-unknown-xyz",
        ]
    )
    listing.start()
    try:
        client, _sm = app_client
        await seed_account(session, listing, "zai", "key-ok", 1, group=None)
        await session.commit()
        await client.post("/api/catalog/refresh")

        rows = {r["model_id"]: r for r in (await client.get("/api/catalog")).json()}
        assert rows["listed-model"]["capabilities"] == ["reasoning", "tools"]
        assert rows["listed-model"]["description"] == "Good at code"
        assert (rows["listed-model"]["context_window"], rows["listed-model"]["max_output"]) == (200_000, 32_000)
        assert {"reasoning", "tools"} <= set(rows["glm-4.6"]["capabilities"])  # from LiteLLM's table
        assert rows["glm-4.6"]["context_window"] == 200_000
        assert rows["plain-unknown-xyz"]["capabilities"] == []
    finally:
        listing.stop()


async def test_a_v1_database_gains_the_new_columns(tmp_path):
    path = tmp_path / "old.db"
    async with aiosqlite.connect(path) as conn:
        await conn.execute(
            "CREATE TABLE catalog (provider VARCHAR(64) NOT NULL, model_id VARCHAR(128) NOT NULL, "
            "display_name VARCHAR(256) NOT NULL, price_in_micros INTEGER, price_out_micros INTEGER, "
            "cache_read_price_micros INTEGER, cache_write_price_micros INTEGER, context_window INTEGER, "
            "first_seen VARCHAR(40) NOT NULL, last_seen VARCHAR(40) NOT NULL, status VARCHAR(16) NOT NULL, "
            "PRIMARY KEY (provider, model_id))"
        )
        await conn.execute("INSERT INTO catalog VALUES ('zai','glm-5.3','',1,2,NULL,NULL,NULL,'t','t','known')")
        await conn.execute("CREATE TABLE schema_version (version INTEGER NOT NULL)")
        await conn.execute("INSERT INTO schema_version VALUES (1)")
        await conn.commit()

    engine = aiswap_db.create_db(path)
    await aiswap_db.init_db(engine)
    await aiswap_db.init_db(engine)  # running again is harmless
    await engine.dispose()

    async with aiosqlite.connect(path) as conn:
        columns = {row[1] for row in await (await conn.execute("PRAGMA table_info(catalog)")).fetchall()}
        version = (await (await conn.execute("SELECT version FROM schema_version")).fetchone())[0]
        kept = await (await conn.execute("SELECT model_id, capabilities, description FROM catalog")).fetchall()
    assert {"capabilities", "description", "max_output"} <= columns
    assert version == aiswap_db.SCHEMA_VERSION
    assert kept == [("glm-5.3", "[]", "")]


async def test_ollama_models_get_capabilities_from_api_show_and_local_ones_are_free(app_client, monkeypatch):
    server = MockProvider(models=["qwen-think:8b", "gpt-oss:120b-cloud", "retired-glm:cloud"])
    server.start()
    try:
        client, _sm = app_client
        monkeypatch.setattr(catalog, "OLLAMA_PORT", server.port)
        created = await client.post(
            "/api/accounts",
            json={"provider": "ollama", "label": "ollama", "base_url_override": f"{server.base_url}/v1"},
        )
        assert created.status_code == 201, created.text  # no API key needed for a local server
        assert created.json()["provider"] == "openai"
        verified = await client.post(f"/api/accounts/{created.json()['id']}/verify")  # as the dashboard does next
        assert verified.json()["ok"] is True, verified.text
        await client.post("/api/catalog/refresh")

        rows = {r["model_id"]: r for r in (await client.get("/api/catalog")).json()}
        local, cloud = rows["qwen-think:8b"], rows["gpt-oss:120b-cloud"]
        assert local["capabilities"] == ["reasoning", "tools"] and local["context_window"] == 131072
        assert (local["price_in_micros"], local["price_out_micros"]) == (0, 0)
        assert cloud["price_in_micros"] is None  # Ollama Cloud bills on its side; the gateway does not know the price
        assert "retired-glm:cloud" not in rows  # Ollama answered 410 Gone: retired, never routed
        assert "retired-glm:cloud" not in [m["id"] for m in (await client.get("/v1/models")).json()["data"]]
        assert (
            await client.post(
                "/v1/chat/completions", json={"model": "qwen-think:8b", "messages": [{"role": "user", "content": "hi"}]}
            )
        ).status_code == 200
    finally:
        server.stop()


async def test_presets_fill_the_base_url_and_only_local_servers_skip_the_key(app_client):
    client, _sm = app_client

    groq = await client.post("/api/accounts", json={"provider": "groq", "label": "groq", "api_key": "gsk-test"})
    assert groq.status_code == 201 and groq.json()["base_url_override"] == "https://api.groq.com/openai/v1"
    studio = await client.post("/api/accounts", json={"provider": "lmstudio", "label": "studio"})
    assert studio.status_code == 201 and studio.json()["base_url_override"] == "http://localhost:1234/v1"
    assert (await client.post("/api/accounts", json={"provider": "groq", "label": "groq-2"})).status_code == 422


async def test_providers_list_offers_native_presets_local_servers_and_custom(app_client):
    client, _sm = app_client
    items = {p["id"]: p for p in (await client.get("/api/providers")).json()}
    assert items["anthropic"]["base_url"] is None
    assert items["ollama"] == {"id": "ollama", "base_url": "http://localhost:11434/v1", "local": True}
    assert items["groq"]["local"] is False and items["custom"]["base_url"] is None
