"""Subscription detection: what is installed and signed in, and what is honestly routable."""

from __future__ import annotations

import base64
import json

from aiswap import subscriptions


def _jwt(claims: dict) -> str:
    def part(data: dict) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")

    return f"{part({'alg': 'none'})}.{part(claims)}.sig"


def _by_id(found: list[subscriptions.Subscription]) -> dict[str, subscriptions.Subscription]:
    return {item.id: item for item in found}


def test_nothing_installed_nothing_signed_in(monkeypatch, tmp_path):
    monkeypatch.setenv("AISWAP_FAKE_HOME", str(tmp_path))
    monkeypatch.setattr(subscriptions.shutil, "which", lambda _name: None)

    found = _by_id(subscriptions.detect())

    assert set(found) == {"chatgpt", "claude", "gemini"}
    assert all(not item.cli_installed and not item.logged_in for item in found.values())
    assert found["chatgpt"].routable and found["chatgpt"].status == "blocked"
    assert "npm i -g @openai/codex" in found["chatgpt"].install_hint
    assert found["claude"].routable and found["claude"].status == "needs_setup"
    assert "npm i -g @anthropic-ai/claude-code" in found["claude"].install_hint
    assert not found["gemini"].routable and found["gemini"].status == "not_supported"


def test_logins_are_detected_without_exposing_any_token(monkeypatch, tmp_path):
    monkeypatch.setenv("AISWAP_FAKE_HOME", str(tmp_path))
    monkeypatch.setattr(subscriptions.shutil, "which", lambda _name: None)
    secret_codex = _jwt({"https://api.openai.com/auth": {"chatgpt_plan_type": "plus"}})
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex" / "auth.json").write_text(
        json.dumps({"tokens": {"access_token": secret_codex, "refresh_token": "rt-secret-value"}})
    )
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude" / ".credentials.json").write_text(
        json.dumps({"claudeAiOauth": {"accessToken": "sk-ant-oat-secret", "subscriptionType": "max"}})
    )
    (tmp_path / ".gemini").mkdir()
    (tmp_path / ".gemini" / "oauth_creds.json").write_text("{}")

    found = _by_id(subscriptions.detect())

    assert found["chatgpt"].logged_in and found["chatgpt"].plan == "plus"
    assert found["claude"].logged_in and found["claude"].plan == "max"
    assert found["gemini"].logged_in
    dumped = json.dumps([item.as_dict() for item in found.values()])
    for secret in (secret_codex, "rt-secret-value", "sk-ant-oat-secret"):
        assert secret not in dumped


def test_chatgpt_is_ready_again_once_openai_accepts_the_sign_in(monkeypatch, tmp_path):
    monkeypatch.setenv("AISWAP_FAKE_HOME", str(tmp_path))
    monkeypatch.setattr(subscriptions.shutil, "which", lambda _name: None)
    monkeypatch.setattr(subscriptions, "CHATGPT_SIGNIN_BLOCKED", False)

    assert _by_id(subscriptions.detect())["chatgpt"].status == "ready"


def test_connected_chatgpt_account_is_reported_as_connected(monkeypatch, tmp_path):
    monkeypatch.setenv("AISWAP_FAKE_HOME", str(tmp_path))
    monkeypatch.setattr(subscriptions.shutil, "which", lambda _name: None)

    found = _by_id(subscriptions.detect({"chatgpt"}))

    assert found["chatgpt"].status == "connected"
    assert found["chatgpt"].next_step == "Add another ChatGPT account"


async def test_subscriptions_endpoint(app_client, session, monkeypatch, tmp_path):
    client, _sm = app_client
    monkeypatch.setenv("AISWAP_FAKE_HOME", str(tmp_path))
    monkeypatch.setattr(subscriptions.shutil, "which", lambda _name: None)

    response = await client.get("/api/subscriptions")

    assert response.status_code == 200
    assert [item["id"] for item in response.json()] == ["chatgpt", "claude", "gemini"]
