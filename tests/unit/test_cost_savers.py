"""Cost savers: prompt-cache markers kept for Anthropic keys, plan load spread, OpenCode model sync."""

from __future__ import annotations

import json
from types import SimpleNamespace

from aiswap import configure as cfg
from aiswap import engine, plan_usage, router, secrets
from aiswap.config import Settings
from aiswap.proxy.translate import anthropic_request_to_payload, anthropic_usage


def _account(provider: str, base_url: str | None = None, kind: str = "api_key", account_id: int = 1) -> object:
    return SimpleNamespace(provider=provider, base_url_override=base_url, kind=kind, id=account_id)


CLAUDE_CODE_STYLE = {
    "model": "claude-haiku-5-5",
    "max_tokens": 100,
    "system": [{"type": "text", "text": "big system prompt", "cache_control": {"type": "ephemeral"}}],
    "tools": [{"name": "Read", "input_schema": {"type": "object"}, "cache_control": {"type": "ephemeral"}}],
    "messages": [
        {"role": "user", "content": [{"type": "text", "text": "hi", "cache_control": {"type": "ephemeral"}}]},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "Read", "input": {}}]},
        {
            "role": "user",
            "content": [
                {"type": "tool_result", "tool_use_id": "t1", "content": "x", "cache_control": {"type": "ephemeral"}}
            ],
        },
    ],
    "output_config": {"effort": "medium"},
}


def test_claude_code_cache_markers_survive_translation():
    payload = anthropic_request_to_payload(CLAUDE_CODE_STYLE)

    assert payload["messages"][0]["content"] == [
        {"type": "text", "text": "big system prompt", "cache_control": {"type": "ephemeral"}}
    ]
    assert payload["messages"][1]["content"][0]["cache_control"] == {"type": "ephemeral"}
    assert payload["messages"][3]["content"][0]["cache_control"] == {"type": "ephemeral"}  # on the tool result
    assert payload["tools"][0]["cache_control"] == {"type": "ephemeral"}
    assert payload["reasoning_effort"] == "medium"


def test_markers_go_to_anthropic_keys_only():
    payload = anthropic_request_to_payload(CLAUDE_CODE_STYLE)
    settings = Settings()

    native = engine._call_kwargs(_account("anthropic"), "k", payload, settings)
    other = engine._call_kwargs(_account("openai", "https://api.z.ai/api/paas/v4"), "k", payload, settings)

    assert "cache_control" in json.dumps(native["messages"]) and "cache_control" in json.dumps(native["tools"])
    assert "cache_control" not in json.dumps(other["messages"]) + json.dumps(other["tools"])
    assert native["reasoning_effort"] == "medium"


def test_anthropic_clients_see_input_without_the_cached_part():
    usage = anthropic_usage({"tokens_in": 10_000, "tokens_out": 50, "cache_read": 8_000, "cache_write": 1_000})
    assert usage == {
        "input_tokens": 1_000,
        "output_tokens": 50,
        "cache_read_input_tokens": 8_000,
        "cache_creation_input_tokens": 1_000,
    }


def test_the_plan_with_more_room_left_goes_first():
    plan_usage.record(1, {"unifiedWindows": {"seven_day": {"utilization": 0.9, "resetsAt": 1}}})
    plan_usage.record(2, {"unifiedWindows": {"seven_day": {"utilization": 0.2, "resetsAt": 1}}})
    busy, free = (_account("claude-cli", kind="oauth_subscription", account_id=i) for i in (1, 2))

    ranked = sorted([busy, free], key=lambda a: router._cost_rank(a, None))

    assert [a.id for a in ranked] == [2, 1]
    assert router._cost_rank(free, None) < router._cost_rank(_account("anthropic", account_id=3), 1)


def test_a_used_up_window_rests_the_plan_until_its_reset():
    import time

    plan_usage.record(
        5, {"unifiedWindows": {"five_hour": {"utilization": 1.0, "resetsAt": time.time() + 3600, "status": "rejected"}}}
    )
    seconds = plan_usage.seconds_until_reset_if_blocked(5)
    assert seconds is not None and 3500 < seconds <= 3600
    assert plan_usage.seconds_until_reset_if_blocked(6) is None


def test_opencode_model_list_follows_the_catalogue(monkeypatch, tmp_path):
    monkeypatch.setenv("AISWAP_FAKE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AISWAP_KEYRING_SERVICE", "aiswap-test")
    secrets.set_proxy_token("tok")
    try:
        assert cfg.sync_opencode(["glm-5.3"]) == ""  # not configured: nothing is written
        cfg.configure_opencode(["glm-5.3", "old-model"])
        path = cfg.opencode_config_path()

        note = cfg.sync_opencode(["glm-5.3", "claude-new-9"])

        assert "added 1: claude-new-9" in note and "removed 1: old-model" in note
        models = json.loads(path.read_text(encoding="utf-8"))["provider"]["aiswap"]["models"]
        assert set(models) == {"glm-5.3", "claude-new-9"}
        assert cfg.sync_opencode(["glm-5.3", "claude-new-9"]) == ""  # unchanged: no rewrite, no backup
    finally:
        secrets.delete_proxy_token()
