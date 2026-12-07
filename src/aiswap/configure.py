"""Auto-configure client tools to use the gateway, and roll that back.

Each handler merges an aiswap entry into the tool's own config file, never touching unrelated
settings, and writes a timestamped backup before every change. Rollback removes only the aiswap
entries (so edits made after configuring survive), again after a backup.

Evidence for shapes:
- Claude Code: `env` block of a settings file; per project in `.claude/settings.local.json`, which
  must stay out of git (code.claude.com llm-gateway-connect). ANTHROPIC_MODEL and
  ANTHROPIC_DEFAULT_{OPUS,SONNET,HAIKU}_MODEL choose the models (code.claude.com model-config).
- OpenCode: the V1 `provider.<id>` form with npm "@ai-sdk/openai-compatible" and options.baseURL /
  apiKey. OpenCode 1.x only reads V1, and V2 still reads V1 (opencode.ai migrate-v1), so V1 works
  for both. The global file is ~/.config/opencode/opencode.json or .jsonc, whichever exists.
- Continue: ~/.continue/config.yaml `models:` list entry (openai provider + apiBase).
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

from aiswap import secrets

BASE_URL = "http://127.0.0.1:8787/v1"
ANTHROPIC_BASE_URL = "http://127.0.0.1:8787"
PROVIDER_ID = "aiswap"
BACKUP_SUFFIX = ".aiswap-backup-{ts}"
CLAUDE_MODEL_VARS = (
    "ANTHROPIC_MODEL",
    "ANTHROPIC_DEFAULT_OPUS_MODEL",
    "ANTHROPIC_DEFAULT_SONNET_MODEL",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL",
)
CONTINUE_BLOCK = re.compile(r"\n*# aiswap-begin.*?# aiswap-end\n?", re.DOTALL)


def _home() -> Path:
    return Path(os.environ.get("AISWAP_FAKE_HOME", str(Path.home())))


def _backup(path: Path) -> Path | None:
    if not path.exists():
        return None
    backup = path.with_name(path.name + BACKUP_SUFFIX.format(ts=time.strftime("%Y%m%d-%H%M%S")))
    backup.write_bytes(path.read_bytes())
    return backup


def _strip_jsonc(raw: str) -> str:
    """JSON with comments and trailing commas → JSON (strings are left untouched)."""
    out: list[str] = []
    i, in_string = 0, False
    while i < len(raw):
        ch = raw[i]
        if in_string:
            out.append(ch)
            if ch == "\\" and i + 1 < len(raw):
                out.append(raw[i + 1])
                i += 1
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
            out.append(ch)
        elif raw.startswith("//", i):
            while i < len(raw) and raw[i] != "\n":
                i += 1
            continue
        elif raw.startswith("/*", i):
            end = raw.find("*/", i + 2)
            i = len(raw) if end < 0 else end + 2
            continue
        else:
            out.append(ch)
        i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


def _has_comments(raw: str) -> bool:
    return _strip_jsonc(raw) != re.sub(r",(\s*[}\]])", r"\1", raw)


def _read_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    raw = path.read_text(encoding="utf-8")
    if not raw.strip():
        return {}
    data = json.loads(_strip_jsonc(raw))
    return data if isinstance(data, dict) else {}


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _get_token() -> str:
    token = secrets.get_proxy_token()
    if not token:
        msg = (
            "proxy token not found in credential store (older install). "
            "Re-run `aiswap init` or paste the token you saved."
        )
        raise RuntimeError(msg)
    return token


def _result(action: str, path: Path, backup: Path | None) -> str:
    lines = [f"{action} → {path}"]
    if backup:
        lines.append(f"backup: {backup}")
    return "\n".join(lines)


# ---- Claude Code (per project) -------------------------------------------------------------


def _claude_settings(project: Path | None) -> Path:
    return (project / ".claude" / "settings.local.json") if project else (_home() / ".claude" / "settings.json")


def _ensure_gitignored(project: Path, entry: str) -> bool:
    gitignore = project / ".gitignore"
    existing = gitignore.read_text(encoding="utf-8") if gitignore.exists() else ""
    if any(line.strip() == entry for line in existing.splitlines()):
        return False
    gitignore.write_text((existing.rstrip() + "\n" if existing.strip() else "") + entry + "\n", encoding="utf-8")
    return True


def configure_claude_code(models: list[str], project: Path | None = None, model: str | None = None) -> str:
    """Point Claude Code at the gateway. With `project`, only that project (settings.local.json)."""
    path = _claude_settings(project)
    if path.exists() and _has_comments(path.read_text(encoding="utf-8")):
        return f"not changed: {path} has comments; add the aiswap env block by hand"
    backup = _backup(path)
    data = _read_json(path)
    env = data.setdefault("env", {})
    env["ANTHROPIC_BASE_URL"] = ANTHROPIC_BASE_URL
    env["ANTHROPIC_AUTH_TOKEN"] = _get_token()
    if model:
        for var in CLAUDE_MODEL_VARS:
            env[var] = model
    _write_json(path, data)
    lines = [_result("configured Claude Code", path, backup)]
    if project and _ensure_gitignored(project, ".claude/settings.local.json"):
        lines.append(f"added .claude/settings.local.json to {project / '.gitignore'}")
    if model and model.startswith("claude"):
        lines.append(
            "note: a Claude model here is served by your connected Claude plan through the tool relay (slower than "
            "Claude Code using the plan directly); with no plan connected it uses an API-key account"
        )
    lines.append("reload the VS Code window (or restart Claude Code) and run /status to check")
    return "\n".join(lines)


def rollback_claude_code(project: Path | None = None) -> str:
    path = _claude_settings(project)
    data = _read_json(path)
    env = data.get("env") or {}
    if env.get("ANTHROPIC_BASE_URL") != ANTHROPIC_BASE_URL:
        return f"nothing to roll back in {path}"
    backup = _backup(path)
    for var in ("ANTHROPIC_BASE_URL", "ANTHROPIC_AUTH_TOKEN", *CLAUDE_MODEL_VARS):
        env.pop(var, None)
    if not env:
        data.pop("env", None)
    if project and not data:
        path.unlink()
        return _result("rolled back Claude Code (file removed, it held only aiswap settings)", path, backup)
    _write_json(path, data)
    return _result("rolled back Claude Code", path, backup)


# ---- OpenCode ------------------------------------------------------------------------------


def opencode_config_path() -> Path:
    folder = _home() / ".config" / "opencode"
    for name in ("opencode.jsonc", "opencode.json"):
        if (folder / name).exists():
            return folder / name
    return folder / "opencode.json"


def configure_opencode(models: list[str]) -> str:
    """Add an 'aiswap' provider (V1 format) listing every routable model."""
    path = opencode_config_path()
    if path.exists() and _has_comments(path.read_text(encoding="utf-8")):
        return f"not changed: {path} has comments that rewriting would lose; add the aiswap provider by hand"
    backup = _backup(path)
    data = _read_json(path)
    data.get("providers", {}).pop(PROVIDER_ID, None)  # an earlier aiswap version wrote the V2 form
    if data.get("providers") == {}:
        data.pop("providers")
    providers = data.setdefault("provider", {})
    providers[PROVIDER_ID] = {
        "npm": "@ai-sdk/openai-compatible",
        "name": "aiswap gateway",
        "options": {"baseURL": BASE_URL, "apiKey": _get_token()},
        "models": {model: {"name": model} for model in models}
        or {"your-model-id": {"name": "run aiswap refresh, then configure again"}},
    }
    _write_json(path, data)
    return (
        _result("configured opencode", path, backup)
        + f"\nin opencode pick 'aiswap/<model>' ({len(models)} models); restart opencode to load it"
    )


def sync_opencode(models: list[str]) -> str:
    """Keep the aiswap provider's model list in step with the catalogue. Touches nothing unless the user
    configured OpenCode with aiswap and the list actually changed; never rewrites a file with comments."""
    path = opencode_config_path()
    if not path.exists() or _has_comments(path.read_text(encoding="utf-8")):
        return ""
    data = _read_json(path)
    provider = (data.get("provider") or {}).get(PROVIDER_ID)
    if not isinstance(provider, dict) or not models:
        return ""
    current = set((provider.get("models") or {}).keys())
    if current == set(models):
        return ""
    added, removed = sorted(set(models) - current), sorted(current - set(models))
    _backup(path)
    provider["models"] = {model: (provider.get("models") or {}).get(model) or {"name": model} for model in models}
    _write_json(path, data)
    parts = []
    if added:
        parts.append(f"added {len(added)}: {', '.join(added[:8])}{'…' if len(added) > 8 else ''}")
    if removed:
        parts.append(f"removed {len(removed)}: {', '.join(removed[:8])}{'…' if len(removed) > 8 else ''}")
    return "; ".join(parts) + " (restart OpenCode to see them)"


def rollback_opencode() -> str:
    path = opencode_config_path()
    data = _read_json(path)
    if PROVIDER_ID not in data.get("provider", {}) and PROVIDER_ID not in data.get("providers", {}):
        return f"nothing to roll back in {path}"
    backup = _backup(path)
    for key in ("provider", "providers"):
        section = data.get(key)
        if isinstance(section, dict):
            section.pop(PROVIDER_ID, None)
            if not section:
                data.pop(key)
    _write_json(path, data)
    return _result("rolled back opencode", path, backup) + "\nrestart opencode to drop the aiswap models"


# ---- Continue -----------------------------------------------------------------------------


def _continue_path() -> Path:
    return _home() / ".continue" / "config.yaml"


def configure_continue(models: list[str]) -> str:
    path = _continue_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    if "# aiswap-begin" in existing:
        return f"already configured: {path} (aiswap block present)"
    backup = _backup(path)
    model = models[0] if models else "your-model-id"
    block = (
        f"# aiswap-begin (managed by aiswap — safe to delete)\n"
        f"models:\n"
        f"  - name: aiswap {model}\n"
        f"    provider: openai\n"
        f"    model: {model}\n"
        f"    apiBase: {BASE_URL}\n"
        f"    apiKey: {_get_token()}\n"
        f"# aiswap-end\n"
    )
    path.write_text(existing.rstrip() + "\n\n" + block, encoding="utf-8")
    return _result("configured Continue", path, backup)


def rollback_continue() -> str:
    path = _continue_path()
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    if "# aiswap-begin" not in existing:
        return f"nothing to roll back in {path}"
    backup = _backup(path)
    path.write_text(CONTINUE_BLOCK.sub("\n", existing).rstrip() + "\n", encoding="utf-8")
    return _result("rolled back Continue", path, backup)


# ---- VS Code extensions --------------------------------------------------------------------


def configure_vscode(_models: list[str]) -> str:
    # Cline/Roo/Kilo store keys in VS Code secret storage — not safely writable from outside.
    return (
        "VS Code extensions (manual, 30 seconds):\n"
        "  Cline/Roo/Kilo → Settings → API Provider: 'OpenAI Compatible'\n"
        f"  Base URL: {BASE_URL}\n"
        "  API Key: <your proxy token> (dashboard → Settings → copy)\n"
        "  Model: any id from the dashboard's Models page\n"
        "  Claude Code extension: aiswap configure claude-code --project <folder> --model <id>"
    )


HANDLERS = {
    "claude-code": configure_claude_code,
    "opencode": configure_opencode,
    "continue": configure_continue,
    "vscode": configure_vscode,
}
ROLLBACKS = {
    "claude-code": rollback_claude_code,
    "opencode": rollback_opencode,
    "continue": rollback_continue,
}

# Claude Code is left out on purpose: configured globally, every Claude Code request would carry tools,
# skip a Claude plan and land on a paid API key. Configure it per project instead.
SAFE_ALL = ["opencode", "continue"]
MANUAL = ["vscode"]
