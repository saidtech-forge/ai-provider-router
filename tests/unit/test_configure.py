"""Auto-configure handlers and their rollback, against real config files under a fake home."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from aiswap import configure as cfg
from aiswap import secrets


@pytest.fixture()
def home(monkeypatch, tmp_path):
    monkeypatch.setenv("AISWAP_FAKE_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AISWAP_KEYRING_SERVICE", "aiswap-test")
    secrets.set_proxy_token("tok-config-123")
    yield tmp_path / "home"
    secrets.delete_proxy_token()


OWNER_STYLE_OPENCODE = """{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {"context7": {"type": "remote", "url": "https://mcp.context7.com/mcp"}},
  "disabled_providers": ["x"],
  "provider": {
    "zai": {"npm": "@ai-sdk/openai-compatible", "options": {"baseURL": "https://api.z.ai/api/paas/v4"},
            "models": {"glm-5.3": {}},},
  },
}
"""


def test_opencode_uses_the_existing_jsonc_and_the_v1_format(home):
    path = home / ".config" / "opencode" / "opencode.jsonc"
    path.parent.mkdir(parents=True)
    path.write_text(OWNER_STYLE_OPENCODE, encoding="utf-8")

    result = cfg.configure_opencode(["glm-5.3", "kimi-k3"])

    assert "configured opencode" in result and str(path) in result
    assert not (home / ".config" / "opencode" / "opencode.json").exists()  # no second config file
    data = json.loads(path.read_text(encoding="utf-8"))
    aiswap = data["provider"]["aiswap"]
    assert aiswap["npm"] == "@ai-sdk/openai-compatible"
    assert aiswap["options"] == {"baseURL": "http://127.0.0.1:8787/v1", "apiKey": "tok-config-123"}
    assert set(aiswap["models"]) == {"glm-5.3", "kimi-k3"}
    assert data["provider"]["zai"]["options"]["baseURL"] == "https://api.z.ai/api/paas/v4"  # untouched
    assert data["mcp"]["context7"]["url"] == "https://mcp.context7.com/mcp"
    assert "providers" not in data
    assert len(list(path.parent.glob("opencode.jsonc.aiswap-backup-*"))) == 1


def test_opencode_rollback_removes_only_aiswap_and_keeps_later_edits(home):
    path = home / ".config" / "opencode" / "opencode.jsonc"
    path.parent.mkdir(parents=True)
    path.write_text(OWNER_STYLE_OPENCODE, encoding="utf-8")
    cfg.configure_opencode(["glm-5.3"])
    data = json.loads(path.read_text(encoding="utf-8"))
    data["theme"] = "added-after-configure"
    path.write_text(json.dumps(data), encoding="utf-8")

    result = cfg.rollback_opencode()

    assert "rolled back opencode" in result
    after = json.loads(path.read_text(encoding="utf-8"))
    assert "aiswap" not in after["provider"] and "zai" in after["provider"]
    assert after["theme"] == "added-after-configure"
    assert cfg.rollback_opencode().startswith("nothing to roll back")


def test_opencode_cleans_up_the_old_v2_entry(home):
    path = home / ".config" / "opencode" / "opencode.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"providers": {"aiswap": {"package": "x"}}}), encoding="utf-8")

    cfg.configure_opencode(["glm-5.3"])

    data = json.loads(path.read_text(encoding="utf-8"))
    assert "providers" not in data and "aiswap" in data["provider"]


def test_files_with_comments_are_never_rewritten(home):
    path = home / ".config" / "opencode" / "opencode.jsonc"
    path.parent.mkdir(parents=True)
    original = '{\n  // my notes\n  "provider": {}\n}\n'
    path.write_text(original, encoding="utf-8")

    assert cfg.configure_opencode(["glm-5.3"]).startswith("not changed")
    assert path.read_text(encoding="utf-8") == original


def test_claude_code_per_project_with_model_gitignore_and_rollback(home, tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    (project / ".gitignore").write_text("node_modules/\n", encoding="utf-8")

    result = cfg.configure_claude_code([], project, "glm-5.3")

    settings = project / ".claude" / "settings.local.json"
    env = json.loads(settings.read_text(encoding="utf-8"))["env"]
    assert env["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:8787"
    assert env["ANTHROPIC_AUTH_TOKEN"] == "tok-config-123"  # noqa: S105
    assert all(env[var] == "glm-5.3" for var in cfg.CLAUDE_MODEL_VARS)
    assert (project / ".gitignore").read_text(encoding="utf-8") == "node_modules/\n.claude/settings.local.json\n"
    assert "added .claude/settings.local.json" in result
    assert not (home / ".claude" / "settings.json").exists()  # the global file is untouched
    cfg.configure_claude_code([], project, "glm-5.3")
    assert (project / ".gitignore").read_text(encoding="utf-8").count("settings.local.json") == 1

    rolled = cfg.rollback_claude_code(project)

    assert "file removed" in rolled and not settings.exists()


def test_claude_code_rollback_keeps_other_settings(home, tmp_path):
    project = tmp_path / "proj"
    settings = project / ".claude" / "settings.local.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({"permissions": {"allow": ["Bash"]}, "env": {"MY_VAR": "1"}}), encoding="utf-8")
    cfg.configure_claude_code([], project, None)

    cfg.rollback_claude_code(project)

    assert json.loads(settings.read_text(encoding="utf-8")) == {
        "permissions": {"allow": ["Bash"]},
        "env": {"MY_VAR": "1"},
    }


def test_claude_model_warning_and_global_mode(home):
    result = cfg.configure_claude_code([], None, "claude-sonnet-5-5")
    assert "tool relay" in result
    assert json.loads((home / ".claude" / "settings.json").read_text(encoding="utf-8"))["env"]["ANTHROPIC_MODEL"]
    assert "rolled back" in cfg.rollback_claude_code(None)


def test_continue_configure_and_rollback(home):
    path = home / ".continue" / "config.yaml"
    path.parent.mkdir(parents=True)
    path.write_text("name: mine\n", encoding="utf-8")

    assert "configured Continue" in cfg.configure_continue(["glm-5.3"])
    assert "already configured" in cfg.configure_continue(["glm-5.3"])
    assert "rolled back Continue" in cfg.rollback_continue()

    assert path.read_text(encoding="utf-8") == "name: mine\n"


def test_opencode_titles_go_to_the_small_model_and_follow_it(home):
    path = home / ".config" / "opencode" / "opencode.json"
    result = cfg.configure_opencode(["glm-5.3", "claude-haiku-4-5"], ("claude-haiku-4-5", "flat-rate plan"))

    assert "titles use aiswap/claude-haiku-4-5 (flat-rate plan)" in result
    assert json.loads(path.read_text(encoding="utf-8"))["agents"] == {"title": {"model": "aiswap/claude-haiku-4-5"}}
    assert cfg.sync_opencode(["glm-5.3", "claude-haiku-4-5"], ("claude-haiku-4-5", "flat-rate plan")) == ""

    note = cfg.sync_opencode(["glm-5.3", "glm-4.5-flash"], ("glm-4.5-flash", "local server"))  # haiku is gone
    assert "titles now use aiswap/glm-4.5-flash" in note
    assert json.loads(path.read_text(encoding="utf-8"))["agents"] == {"title": {"model": "aiswap/glm-4.5-flash"}}

    assert "titles follow the session's model again" in cfg.sync_opencode(["glm-5.3"], None)
    assert "agents" not in json.loads(path.read_text(encoding="utf-8"))  # no empty husk left behind


def test_opencode_never_touches_a_title_model_the_owner_chose(home):
    path = home / ".config" / "opencode" / "opencode.json"
    cfg.configure_opencode(["glm-5.3"], ("claude-haiku-4-5", "flat-rate plan"))
    data = json.loads(path.read_text(encoding="utf-8"))
    data["agents"] = {"title": {"model": "zai/glm-5.3", "variant": "high"}, "summary": {"model": "zai/glm-5.3"}}
    path.write_text(json.dumps(data), encoding="utf-8")

    cfg.configure_opencode(["glm-5.3"], ("claude-haiku-4-5", "flat-rate plan"))
    cfg.sync_opencode(["glm-5.3", "kimi-k3"], ("claude-haiku-4-5", "flat-rate plan"))

    agents = json.loads(path.read_text(encoding="utf-8"))["agents"]
    assert agents["title"] == {"model": "zai/glm-5.3", "variant": "high"}


def test_opencode_rollback_removes_the_title_model_it_wrote_and_nothing_else(home):
    path = home / ".config" / "opencode" / "opencode.json"
    cfg.configure_opencode(["glm-5.3"], ("claude-haiku-4-5", "flat-rate plan"))
    data = json.loads(path.read_text(encoding="utf-8"))
    data["agents"]["summary"] = {"model": "zai/glm-5.3"}
    path.write_text(json.dumps(data), encoding="utf-8")

    assert "rolled back opencode" in cfg.rollback_opencode()

    after = json.loads(path.read_text(encoding="utf-8"))
    assert after["agents"] == {"summary": {"model": "zai/glm-5.3"}} and "provider" not in after


def test_claude_code_background_tasks_use_the_small_model(home, tmp_path):
    project = tmp_path / "proj"
    project.mkdir()

    result = cfg.configure_claude_code([], project, "glm-5.3", ("glm-4.5-flash", "local server"))

    env = json.loads((project / ".claude" / "settings.local.json").read_text(encoding="utf-8"))["env"]
    assert env["ANTHROPIC_MODEL"] == "glm-5.3" and env["ANTHROPIC_DEFAULT_SONNET_MODEL"] == "glm-5.3"
    assert env["ANTHROPIC_DEFAULT_HAIKU_MODEL"] == "glm-4.5-flash"
    assert "background tasks use glm-4.5-flash (local server)" in result

    cfg.configure_claude_code([], project, "glm-5.3", ("glm-5.3", "flat-rate plan"))  # same as the main model
    env = json.loads((project / ".claude" / "settings.local.json").read_text(encoding="utf-8"))["env"]
    assert all(env[var] == "glm-5.3" for var in cfg.CLAUDE_MODEL_VARS)


def test_cli_requires_a_scope_for_claude_code_and_rolls_back_all(home, monkeypatch):
    from aiswap import cli

    monkeypatch.setattr(cli, "_pools_for_config", lambda: ["glm-5.3"])
    monkeypatch.setattr(cli, "_side_model", lambda option, main_model: None)
    runner = CliRunner()
    refused = runner.invoke(cli.app, ["configure", "claude-code"])
    assert refused.exit_code == 2 and "--project" in refused.output

    assert runner.invoke(cli.app, ["configure", "all"]).exit_code == 0
    assert "aiswap" in json.loads(Path(cfg.opencode_config_path()).read_text(encoding="utf-8"))["provider"]
    rolled = runner.invoke(cli.app, ["configure", "all", "--rollback"])
    assert rolled.exit_code == 0 and "rolled back opencode" in rolled.output
    assert "provider" not in json.loads(Path(cfg.opencode_config_path()).read_text(encoding="utf-8"))
