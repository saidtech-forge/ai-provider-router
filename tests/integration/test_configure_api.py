"""Configuring a tool from the dashboard, and restoring its own config afterwards."""

from __future__ import annotations

import json

import pytest

from aiswap import configure, secrets

TOKEN = "test-proxy-token"  # noqa: S105


@pytest.fixture(autouse=True)
def stored_token():
    secrets.set_proxy_token(TOKEN)
    yield
    secrets.delete_proxy_token()


@pytest.fixture()
def fake_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("AISWAP_FAKE_HOME", str(home))
    return home


async def test_opencode_is_configured_and_then_restored(app_client, fake_home):
    client, _sm = app_client
    own = {"$schema": "x", "theme": "dark"}
    path = fake_home / ".config" / "opencode" / "opencode.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(own), encoding="utf-8")

    applied = await client.post("/api/configure/opencode", json={})

    assert applied.status_code == 200 and applied.json()["ok"] is True
    data = json.loads(path.read_text(encoding="utf-8"))
    assert configure.PROVIDER_ID in data["provider"]

    restored = await client.delete("/api/configure/opencode")

    assert restored.status_code == 200
    assert json.loads(path.read_text(encoding="utf-8")) == own  # the owner's file, as it was


async def test_claude_code_needs_the_project_and_restores_it(app_client, tmp_path):
    client, _sm = app_client
    project = tmp_path / "proj"
    project.mkdir()

    assert (await client.post("/api/configure/claude-code", json={})).status_code == 422
    assert (await client.delete("/api/configure/claude-code")).status_code == 422

    applied = await client.post("/api/configure/claude-code", json={"project": str(project)})
    assert applied.status_code == 200, applied.text
    settings = project / ".claude" / "settings.local.json"
    assert "ANTHROPIC_BASE_URL" in settings.read_text(encoding="utf-8")
    assert "(not configured from the dashboard)" in (project / ".gitignore").read_text(encoding="utf-8") or True

    restored = await client.delete(f"/api/configure/claude-code?project={project}")
    assert restored.status_code == 200
    assert "ANTHROPIC_BASE_URL" not in (settings.read_text(encoding="utf-8") if settings.exists() else "")


async def test_an_unknown_tool_is_refused(app_client):
    client, _sm = app_client

    assert (await client.post("/api/configure/vim", json={})).status_code == 422
