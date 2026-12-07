"""Claude plan accounts served by the local `claude` CLI: consent, safety flags, routing, failover."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select
from tests.conftest import seed_account

from aiswap import claude_cli, secrets, subscriptions
from aiswap.models import Cooldown, UsageEvent

FAKE = str(Path(__file__).resolve().parents[1] / "fake_claude.py")


@pytest.fixture()
def fake_cli(monkeypatch, tmp_path):
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / ".credentials.json").write_text(
        json.dumps({"claudeAiOauth": {"accessToken": "sk-ant-oat-never-read", "subscriptionType": "max"}})
    )
    log = tmp_path / "calls.jsonl"
    monkeypatch.setenv("AISWAP_FAKE_HOME", str(home))
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(log))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "must-not-reach-the-cli")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "http://127.0.0.1:8787")
    monkeypatch.setattr(claude_cli, "cli_command", lambda: [sys.executable, FAKE])
    monkeypatch.setattr(subscriptions, "_cli_version", lambda _name: (True, "2.1.336 (fake)"))
    return log


def _calls(log: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


async def _connect(client: Any, **body: Any) -> Any:
    return await client.post("/api/subscriptions/claude/connect", json={"acknowledge_terms": True, **body})


async def _chat(client: Any, model: str, **extra: Any) -> Any:
    return await client.post(
        "/v1/chat/completions", json={"model": model, "messages": [{"role": "user", "content": "hi"}], **extra}
    )


async def test_connecting_requires_the_terms_acknowledgement(app_client, fake_cli):
    client, _sm = app_client

    refused = await client.post("/api/subscriptions/claude/connect", json={})

    assert refused.status_code == 422 and "own risk" in refused.json()["detail"]
    assert not [a for a in (await client.get("/api/accounts")).json() if a["kind"] == "oauth_subscription"]


async def test_connecting_requires_a_signed_in_cli(app_client, fake_cli, monkeypatch, tmp_path):
    client, _sm = app_client
    monkeypatch.setenv("AISWAP_FAKE_HOME", str(tmp_path / "nobody"))

    refused = await _connect(client)

    assert refused.status_code == 422 and "sign in" in refused.json()["detail"]


async def test_connect_creates_one_account_with_models_and_no_secret(app_client, fake_cli):
    client, _sm = app_client

    created = await _connect(client)

    assert created.status_code == 201
    account = created.json()
    assert (account["provider"], account["label"], account["tos_ack"]) == ("claude-cli", "claude-max", True)
    assert "sk-ant" not in json.dumps(account)
    assert (await _connect(client)).status_code == 409  # the same login cannot be added twice
    models = {m["model_id"] for m in (await client.get("/api/catalog")).json() if m["provider"] == "claude-max"}
    assert {"opus", "sonnet", "haiku"} <= models
    subs = {s["id"]: s for s in (await client.get("/api/subscriptions")).json()}
    assert subs["claude"]["status"] == "connected"


async def test_requests_run_the_cli_isolated_with_only_web_tools(app_client, fake_cli):
    client, sm = app_client
    await _connect(client)

    plain = await _chat(client, "sonnet")
    streamed = await _chat(client, "sonnet", stream=True)
    anthropic = await client.post(
        "/v1/messages",
        json={
            "model": "sonnet",
            "max_tokens": 50,
            "system": "be brief",
            "messages": [
                {"role": "user", "content": "first"},
                {"role": "assistant", "content": "ok"},
                {"role": "user", "content": "second"},
            ],
        },
    )

    assert plain.json()["choices"][0]["message"]["content"] == "hello"
    assert plain.json()["usage"]["prompt_tokens"] == 10
    deltas = [
        json.loads(line[6:])["choices"][0]["delta"].get("content", "")
        for line in streamed.text.splitlines()
        if line.startswith("data: {") and json.loads(line[6:]).get("choices")
    ]
    assert "".join(deltas) == "hello"  # the duplicate full message after the deltas is not repeated
    assert anthropic.json()["content"][0]["text"] == "hello"

    calls = _calls(fake_cli)
    assert len(calls) == 3
    for call in calls:
        argv = call["argv"]
        assert argv[argv.index("--tools") + 1] == "WebSearch,WebFetch"  # Claude's own tools: web only, no files
        assert argv[argv.index("--allowedTools") + 1] == "WebSearch,WebFetch"
        assert "--strict-mcp-config" in argv and "--mcp-config" not in argv  # no tools offered, no MCP at all
        assert argv[argv.index("--input-format") + 1] == "stream-json"
        assert argv[argv.index("--setting-sources") + 1] == "project"
        assert "--no-session-persistence" in argv and "-p" in argv
        assert call["cwd_files"] == []  # an empty working directory: no project files, no CLAUDE.md
        assert call["ANTHROPIC_API_KEY"] is False and call["ANTHROPIC_BASE_URL"] is False
        assert call["CLAUDE_CODE_DISABLE_CLAUDE_MDS"] == "1"  # the owner's personal CLAUDE.md never loads
    last = calls[2]
    assert last["system_prompt"] == "be brief"  # passed in a file, never on the command line
    assert "[user]\nfirst" in last["stdin"] and "[assistant]\nok" in last["stdin"]
    assert "[user]\nsecond\n\nContinue as the assistant" in last["stdin"]
    async with sm() as session:
        events = (await session.execute(select(UsageEvent))).scalars().all()
        assert len(events) == 3 and all(e.cost_micros == 0 for e in events)


async def test_tool_requests_are_served_by_the_plan_through_the_relay(app_client, fake_cli, session, mock_server):
    """Agent traffic no longer skips the plan: the CLI is started with the caller's tools as an MCP server."""
    client, sm = app_client
    created = (await _connect(client)).json()
    backup = await seed_account(session, mock_server, "api-backup", "key-ok", 1, group=None)
    await session.commit()
    await client.put(
        "/api/pools/mock-tool",
        json={
            "entries": [
                {"account_id": created["id"], "position": 1, "preferred": True},
                {"account_id": backup.id, "position": 2, "preferred": False},
            ]
        },
    )

    response = await _chat(
        client, "mock-tool", tools=[{"type": "function", "function": {"name": "get_weather", "parameters": {}}}]
    )

    assert response.status_code == 200
    argv = _calls(fake_cli)[-1]["argv"]
    assert "--mcp-config" in argv
    assert argv[argv.index("--allowedTools") + 1] == "WebSearch,WebFetch,mcp__aiswap__*"
    async with sm() as fresh:
        event = (await fresh.execute(select(UsageEvent))).scalars().one()
        assert json.loads(event.failover_chain) == [created["label"]]


@pytest.mark.parametrize("model", ["fake-limit", "fake-silent", "fake-weekly"])
async def test_plan_usage_limit_rests_the_account(app_client, fake_cli, model):
    client, sm = app_client
    created = (await _connect(client)).json()
    await client.put(
        f"/api/pools/{model}", json={"entries": [{"account_id": created["id"], "position": 1, "preferred": True}]}
    )

    assert (await _chat(client, model)).status_code == 502

    async with sm() as session:
        cooldown = await session.get(Cooldown, created["id"])
        assert cooldown is not None and cooldown.reason == "quota"


async def test_a_second_claude_login_uses_its_own_config_dir(app_client, fake_cli, tmp_path):
    client, _sm = app_client
    second = tmp_path / "work-claude"
    second.mkdir()
    (second / ".credentials.json").write_text(
        json.dumps({"claudeAiOauth": {"accessToken": "x", "subscriptionType": "pro"}})
    )
    await _connect(client)

    created = await _connect(client, config_dir=str(second))
    assert created.status_code == 201 and created.json()["label"] == "claude-pro"
    await client.put(
        "/api/pools/sonnet", json={"entries": [{"account_id": created.json()["id"], "position": 1, "preferred": True}]}
    )
    assert (await _chat(client, "sonnet")).status_code == 200

    assert _calls(fake_cli)[-1]["CLAUDE_CONFIG_DIR"] == str(second)
    verify = await client.post(f"/api/accounts/{created.json()['id']}/verify")
    assert verify.json()["ok"] is True


def test_first_message_building_refuses_empty_conversations():
    from aiswap import relay

    with pytest.raises(claude_cli.UpstreamError):
        relay.transcript({"messages": [{"role": "system", "content": "only system"}]})
    system, text = relay.transcript(
        {"messages": [{"role": "user", "content": [{"type": "text", "text": "a"}, {"type": "image_url"}]}]}
    )
    assert (system, text) == ("You are a helpful assistant.", "a")


PROFILE_TOKEN = "sk-ant-oat01-" + "x" * 60


async def test_a_setup_token_profile_is_kept_in_the_credential_store_and_handed_only_to_the_cli(
    app_client, fake_cli, monkeypatch, tmp_path
):
    client, sm = app_client
    monkeypatch.setenv("AISWAP_FAKE_HOME", str(tmp_path / "no-login-needed"))

    assert (await _connect(client, oauth_token="not-a-token")).status_code == 422  # noqa: S106
    created = await _connect(client, oauth_token=PROFILE_TOKEN)
    assert created.status_code == 201, created.text
    account = created.json()
    assert account["label"] == "claude-token" and PROFILE_TOKEN not in json.dumps(account)
    assert (await _connect(client, oauth_token=PROFILE_TOKEN)).status_code == 409

    async with sm() as session:
        from aiswap.models import Account

        row = await session.get(Account, account["id"])
        assert PROFILE_TOKEN not in row.secret_refs
    assert secrets.get_secret(f"account:{account['id']}:oauth_access") == PROFILE_TOKEN
    assert (await client.post(f"/api/accounts/{account['id']}/verify")).json()["ok"] is True

    await client.put(
        "/api/pools/sonnet", json={"entries": [{"account_id": account["id"], "position": 1, "preferred": True}]}
    )
    assert (await _chat(client, "sonnet")).status_code == 200
    assert _calls(fake_cli)[-1]["CLAUDE_CODE_OAUTH_TOKEN"] == PROFILE_TOKEN

    assert (await client.delete(f"/api/accounts/{account['id']}?confirm=true")).status_code == 200
    assert secrets.get_secret(f"account:{account['id']}:oauth_access") is None


async def test_the_normal_login_account_never_receives_a_token(app_client, fake_cli):
    client, _sm = app_client
    await _connect(client)
    assert (await _chat(client, "sonnet")).status_code == 200
    assert _calls(fake_cli)[-1]["CLAUDE_CODE_OAUTH_TOKEN"] is None


async def test_a_weekly_limit_rests_the_account_until_its_stated_reset(app_client, fake_cli):
    client, sm = app_client
    created = (await _connect(client)).json()
    await client.put(
        "/api/pools/fake-weekly", json={"entries": [{"account_id": created["id"], "position": 1, "preferred": True}]}
    )

    await _chat(client, "fake-weekly")

    async with sm() as session:
        cooldown = await session.get(Cooldown, created["id"])
        assert cooldown.reason == "quota" and cooldown.header_source == "retry-after"
        assert cooldown.duration_s > 3 * 3600  # far beyond the 30-minute default: rests until the reset


async def test_a_huge_system_prompt_with_special_characters_survives(app_client, fake_cli):
    """Claude Code's own system prompt is far longer than cmd.exe's 8191-character command line."""
    client, _sm = app_client
    await _connect(client)
    system = ('Use "quotes", 100% care, & <tags>; ^carets^ and !bangs!\n' * 400).strip()

    response = await client.post(
        "/v1/chat/completions",
        json={
            "model": "sonnet",
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": "hi"}],
        },
    )

    assert response.status_code == 200
    call = _calls(fake_cli)[-1]
    assert call["system_prompt"] == system and len(system) > 20_000
    assert all(len(arg) < 1000 for arg in call["argv"])
