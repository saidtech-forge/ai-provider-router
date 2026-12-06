"""PC credential discovery: parsers against a fake home + import/dedup integration (owner request)."""

from __future__ import annotations

import json
import os
from pathlib import Path

from tests.conftest import seed_account

from aiswap import secrets
from aiswap.discovery import scan


def _make_fake_home(monkeypatch, tmp_path: Path, files: dict[str, object]) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("AISWAP_FAKE_HOME", str(home))
    for rel, content in files.items():
        target = home / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(content) if not isinstance(content, str) else content, encoding="utf-8")
    for var in list(os.environ):
        if var.endswith("_API_KEY") or var in {"ANTHROPIC_AUTH_TOKEN", "GOOGLE_API_KEY"}:
            monkeypatch.delenv(var, raising=False)


def test_scan_finds_opencode_api_keys(monkeypatch, tmp_path):
    _make_fake_home(
        monkeypatch,
        tmp_path,
        {
            ".local/share/opencode/auth.json": {
                "zai": {"type": "api_key", "key": "key-zai-1234567890"},
                "zai-coding-plan": {"type": "api_key", "key": "key-zcp-1234567890"},
                "some-oauth-provider": {"type": "oauth", "key": "not-a-key"},
            }
        },
    )
    result = scan()
    providers = {c.label: c for c in result.candidates}
    assert "zai" in providers and "zai-coding-plan" in providers
    assert providers["zai"].base_url == "https://api.z.ai/api/paas/v4"
    assert providers["zai-coding-plan"].base_url == "https://api.z.ai/api/coding/paas/v4"
    assert all("some-oauth" not in c.label for c in result.candidates)


def test_scan_env_vars(monkeypatch, tmp_path):
    _make_fake_home(monkeypatch, tmp_path, {})
    monkeypatch.setenv("OPENAI_API_KEY", "sk-env-key-1234567890")
    result = scan()
    assert any(c.provider == "openai" and c.label == "openai-env" for c in result.candidates)
    monkeypatch.delenv("OPENAI_API_KEY")


def test_scan_reports_oauth_without_importing(monkeypatch, tmp_path):
    _make_fake_home(
        monkeypatch,
        tmp_path,
        {
            ".claude/.credentials.json": {
                "claudeAiOauth": {"accessToken": "tok" * 40, "rateLimitTier": "max_20x"}
            },
            ".codex/auth.json": {"auth_mode": "chatgpt", "OPENAI_API_KEY": None, "tokens": {"id_token": "x"}},
        },
    )
    result = scan()
    assert not result.candidates
    assert any("claude" in n.lower() for n in result.notes)
    assert any("codex" in n.lower() for n in result.notes)


async def test_scan_endpoint_imports_and_dedupes(app_client, session, mock_server, monkeypatch, tmp_path):
    monkeypatch.setenv("AISWAP_FAKE_HOME", str(tmp_path / "home"))
    client, _sm = app_client
    await seed_account(session, mock_server, "seeded-openai", "key-ok", 1, group="mock-ok")
    await session.commit()

    body = {
        ".local/share/opencode/auth.json": {
            "zai": {"type": "api_key", "key": "key-zai-abc-12345678"},
            "zai-coding-plan": {"type": "api_key", "key": "key-zcp-abc-12345678"},
        },
        ".codex/auth.json": {"auth_mode": "chatgpt", "OPENAI_API_KEY": None, "tokens": {"id_token": "x"}},
    }
    home = Path(os.environ["AISWAP_FAKE_HOME"])
    oc = home / ".local/share/opencode"
    (oc).mkdir(parents=True, exist_ok=True)
    (home / ".codex").mkdir(parents=True, exist_ok=True)
    (oc / "auth.json").write_text(
        json.dumps(body[".local/share/opencode/auth.json"]), encoding="utf-8"
    )
    (home / ".codex/auth.json").write_text(json.dumps(body[".codex/auth.json"]), encoding="utf-8")

    first = await client.post("/api/accounts/scan")
    assert first.status_code == 200
    data = first.json()
    assert sorted(data["imported"]) == ["zai", "zai-coding-plan"]
    assert any("spike pending" in n or "OAuth" in n or "subscription" in n for n in data["notes"])

    second = await client.post("/api/accounts/scan")
    assert second.json()["imported"] == []

    imported_accounts = (await client.get("/api/accounts")).json()
    zai = next(a for a in imported_accounts if a["label"] == "zai")
    assert zai["state"] == "unverified"
    assert zai["base_url_override"] == "https://api.z.ai/api/paas/v4"
    from sqlalchemy import select as _select

    from aiswap.models import Account as _Account

    zai_row = (
        await session.execute(_select(_Account).where(_Account.label == "zai"))
    ).scalar_one()
    key_ref = json.loads(zai_row.secret_refs)["api_key"]
    assert secrets.get_secret(key_ref) == "key-zai-abc-12345678"


