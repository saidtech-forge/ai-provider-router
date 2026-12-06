"""Auto-configure client tools to use the gateway (owner requirement: automate user actions).

Each handler merges an aiswap block into the tool's own config file — never overwriting
unrelated settings — and writes a timestamped backup before the first change. Idempotent:
re-running updates the aiswap block in place.

Evidence for shapes:
- Claude Code: ~/.claude/settings.json `env` block with ANTHROPIC_BASE_URL/ANTHROPIC_AUTH_TOKEN
  (code.claude.com settings-reference / llm-gateway-connect).
- opencode v2: ~/.config/opencode/opencode.json `providers.<id>` with package
  @opencode/ai/providers/openai-compatible + settings.baseURL/apiKey (opencode.ai docs).
- Continue: ~/.continue/config.yaml `models:` list entry (openai provider + apiBase).
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

from platformdirs import user_config_dir  # noqa: F401 — kept for reference

from aiswap import secrets

BASE_URL = "http://127.0.0.1:8787/v1"
ANTHROPIC_BASE_URL = "http://127.0.0.1:8787"

BACKUP_SUFFIX = ".aiswap-backup-{ts}"


def _home() -> Path:
    return Path(os.environ.get("AISWAP_FAKE_HOME", str(Path.home())))


def _backup(path: Path) -> Path | None:
    if not path.exists():
        return None
    backup = path.with_name(path.name + BACKUP_SUFFIX.format(ts=time.strftime("%Y%m%d-%H%M%S")))
    backup.write_bytes(path.read_bytes())
    return backup


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    raw = path.read_text(encoding="utf-8")
    if not raw.strip():
        return {}
    return json.loads(raw)


def _get_token() -> str:
    token = secrets.get_proxy_token()
    if not token:
        msg = (
            "proxy token not found in credential store (older install). "
            "Re-run `aiswap init` or paste the token you saved."
        )
        raise RuntimeError(msg)
    return token


def _write_result(path: Path, backup: Path | None, what: str) -> str:
    lines = [f"configured {what} → {path}"]
    if backup:
        lines.append(f"backup: {backup}")
    return "\n".join(lines)


def configure_claude_code(pools: list[str]) -> str:
    path = _home() / ".claude" / "settings.json"
    backup = _backup(path)
    data = _read_json(path)
    env = data.setdefault("env", {})
    env["ANTHROPIC_BASE_URL"] = ANTHROPIC_BASE_URL
    env["ANTHROPIC_AUTH_TOKEN"] = _get_token()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return _write_result(path, backup, "Claude Code")


def configure_opencode(pools: list[str]) -> str:
    # opencode documents the global config at ~/.config/opencode/opencode.json on all OSes
    config_dir = _home() / ".config" / "opencode"
    config_dir.mkdir(parents=True, exist_ok=True)
    path = config_dir / "opencode.json"
    backup = _backup(path)
    data = _read_json(path)
    providers = data.setdefault("providers", {})
    models: dict[str, Any] = {}
    for group in pools[:100]:
        models[group] = {"name": group}
    providers["aiswap"] = {
        "name": "aiswap gateway",
        "package": "@opencode/ai/providers/openai-compatible",
        "settings": {"baseURL": BASE_URL, "apiKey": _get_token()},
        "models": models or {"your-model-id": {"name": "run aiswap refresh, then configure again"}},
    }
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    note = (
        _write_result(path, backup, "opencode")
        + "\nusage: in opencode pick 'aiswap/<model>' - any model your accounts list is routed automatically"
        + f" ({len(models)} available)"
    )
    return note


def configure_continue(pools: list[str]) -> str:
    path = _home() / ".continue" / "config.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    if "# aiswap-begin" in existing:
        return f"already configured: {path} (aiswap block present)"
    backup = _backup(path)
    model = pools[0] if pools else "your-model-id"
    token = _get_token()
    block = (
        f"# aiswap-begin (managed by aiswap — safe to delete)\n"
        f"models:\n"
        f"  - name: aiswap {model}\n"
        f"    provider: openai\n"
        f"    model: {model}\n"
        f"    apiBase: {BASE_URL}\n"
        f"    apiKey: {token}\n"
        f"# aiswap-end\n"
    )
    path.write_text(existing.rstrip() + "\n\n" + block, encoding="utf-8")
    return _write_result(path, backup, "Continue")


def configure_vscode(_pools: list[str]) -> str:
    # Cline/Roo/Kilo store keys in VS Code secret storage — not safely writable from outside.
    return (
        "VS Code extensions (manual, 30 seconds):\n"
        "  Cline/Roo/Kilo/Continue → Settings → API Provider: 'OpenAI Compatible'\n"
        f"  Base URL: {BASE_URL}\n"
        "  API Key: <your proxy token> (dashboard → Settings → copy)\n"
        "  Model: one of your pool names"
    )


HANDLERS = {
    "claude-code": configure_claude_code,
    "opencode": configure_opencode,
    "continue": configure_continue,
    "vscode": configure_vscode,
}

SAFE_ALL = ["claude-code", "opencode", "continue"]
MANUAL = ["vscode"]
