"""Auto-configure handlers: merge into real tool configs under a fake home; idempotent; backups."""

from __future__ import annotations

import json
from pathlib import Path

from aiswap import configure as cfg
from aiswap import secrets


async def test_claude_code_merge(monkeypatch, tmp_path):
    monkeypatch.setenv("AISWAP_FAKE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AISWAP_KEYRING_SERVICE", "aiswap-test")
    secrets.set_proxy_token("tok-config-123")
    settings = tmp_path / "home" / ".claude" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({"model": "opus", "permissions": {"allow": ["Bash"]}}), encoding="utf-8")

    result = cfg.configure_claude_code(["glm-5.3"])
    assert "configured Claude Code" in result
    data = json.loads(settings.read_text(encoding="utf-8"))
    assert data["model"] == "opus"  # preserved
    assert data["env"]["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:8787"
    assert data["env"]["ANTHROPIC_AUTH_TOKEN"] == "tok-config-123"  # noqa: S105
    backups = list(settings.parent.glob("settings.json.aiswap-backup-*"))
    assert len(backups) == 1
    secrets.delete_proxy_token()


async def test_opencode_v2_merge(monkeypatch, tmp_path):
    monkeypatch.setenv("AISWAP_FAKE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AISWAP_KEYRING_SERVICE", "aiswap-test")
    secrets.set_proxy_token("tok-config-123")
    result = cfg.configure_opencode(["glm-5.3", "gpt-5.1"])
    assert "configured opencode" in result
    config_path = Path(cfg._home()) / ".config" / "opencode" / "opencode.json"
    data = json.loads(config_path.read_text(encoding="utf-8"))
    provider = data["providers"]["aiswap"]
    assert provider["package"] == "@opencode/ai/providers/openai-compatible"
    assert provider["settings"]["baseURL"] == "http://127.0.0.1:8787/v1"
    assert "glm-5.3" in provider["models"]
    secrets.delete_proxy_token()


async def test_continue_idempotent(monkeypatch, tmp_path):
    monkeypatch.setenv("AISWAP_FAKE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AISWAP_KEYRING_SERVICE", "aiswap-test")
    secrets.set_proxy_token("tok-config-123")
    first = cfg.configure_continue(["glm-5.3"])
    assert "configured Continue" in first
    second = cfg.configure_continue(["glm-5.3"])
    assert "already configured" in second
    secrets.delete_proxy_token()
