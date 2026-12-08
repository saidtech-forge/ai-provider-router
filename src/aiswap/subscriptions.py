"""Subscription logins on this PC: which CLIs are installed, whether they are signed in, and what
the gateway can honestly do with each.

Read-only. Only field presence, the plan name and expiry hints are read; no token value is
returned, logged or stored. ChatGPT/Codex can be routed through the gateway's own sign-in
(OpenAI's "Sign in with ChatGPT" for open-source tools). Claude and Gemini subscriptions cannot:
Anthropic and Google both prohibit routing requests through plan credentials in other tools,
so those are reported with the safe alternative (an API key) instead of being wired in.
"""

from __future__ import annotations

import base64
import json
import shutil
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from aiswap.discovery import _home

# OpenAI's preview token endpoint answers invalid_grant to every code exchange (verified live, six
# sign-ins). Set to False once it accepts the exchange; the sign-in code is otherwise complete.
CHATGPT_SIGNIN_BLOCKED = True


@dataclass
class Subscription:
    id: str
    name: str
    cli: str
    cli_installed: bool
    cli_version: str | None
    logged_in: bool
    plan: str | None
    routable: bool
    status: str  # connected | ready | needs_setup | blocked | not_supported
    reason: str
    next_step: str
    install_hint: str

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _cli_version(name: str) -> tuple[bool, str | None]:
    path = shutil.which(name)
    if path is None:
        return False, None
    try:
        out = subprocess.run(  # noqa: S603 — fixed argument list, resolved executable
            [path, "--version"], capture_output=True, text=True, timeout=8, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return True, None
    text = (out.stdout or out.stderr).strip().splitlines()
    return True, text[0][:80] if text else None


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _jwt_claims(token: str) -> dict[str, Any]:
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload))
    except (IndexError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _codex_login() -> tuple[bool, str | None]:
    data = _read_json(_home() / ".codex" / "auth.json")
    tokens = (data or {}).get("tokens")
    if not isinstance(tokens, dict) or not tokens.get("access_token"):
        return False, None
    auth = _jwt_claims(str(tokens["access_token"])).get("https://api.openai.com/auth", {})
    plan = auth.get("chatgpt_plan_type") if isinstance(auth, dict) else None
    return True, str(plan) if plan else None


def claude_login(config_dir: str | None = None) -> tuple[bool, str | None]:
    base = Path(config_dir) if config_dir else _home() / ".claude"
    return _claude_login_at(base)


def _claude_login() -> tuple[bool, str | None]:
    return _claude_login_at(_home() / ".claude")


def _claude_login_at(base: Path) -> tuple[bool, str | None]:
    data = _read_json(base / ".credentials.json")
    oauth = (data or {}).get("claudeAiOauth")
    if not isinstance(oauth, dict) or not oauth.get("accessToken"):
        return False, None
    plan = oauth.get("subscriptionType")
    return True, str(plan) if plan else None


def _gemini_login() -> tuple[bool, str | None]:
    return (_home() / ".gemini" / "oauth_creds.json").exists(), None


def detect(connected_providers: set[str] | None = None) -> list[Subscription]:
    """One entry per subscription provider. `connected_providers` are those already added as accounts."""
    connected = connected_providers or set()
    result: list[Subscription] = []

    installed, version = _cli_version("codex")
    logged_in, plan = _codex_login()
    is_connected = "chatgpt" in connected
    result.append(
        Subscription(
            id="chatgpt",
            name="ChatGPT / Codex",
            cli="codex",
            cli_installed=installed,
            cli_version=version,
            logged_in=logged_in,
            plan=plan,
            routable=True,
            status="connected" if is_connected else ("blocked" if CHATGPT_SIGNIN_BLOCKED else "ready"),
            reason=(
                "Connected: requests can use your ChatGPT plan."
                if is_connected
                else "OpenAI allows open-source tools to use your ChatGPT plan through its own sign-in. "
                "The gateway signs in separately, so your Codex CLI login is never touched or refreshed. "
                "Known issue: OpenAI's preview currently rejects the final step (invalid_grant), "
                "so connecting may fail until OpenAI fixes it."
            ),
            next_step=(
                "Add another ChatGPT account"
                if is_connected
                else ("Waiting for OpenAI to accept the sign-in" if CHATGPT_SIGNIN_BLOCKED else "Connect ChatGPT")
            ),
            install_hint="" if installed else "Optional: npm i -g @openai/codex (the gateway does not need it)",
        )
    )

    installed, version = _cli_version("claude")
    logged_in, plan = _claude_login()
    claude_connected = "claude-cli" in connected
    if claude_connected:
        claude_status, claude_next = "connected", "Add another Claude account (separate CLAUDE_CONFIG_DIR)"
    elif not installed:
        claude_status, claude_next = "needs_setup", "Install Claude Code, then run `claude` and sign in"
    elif not logged_in:
        claude_status, claude_next = "needs_setup", "Run `claude` in a terminal and sign in with your plan"
    else:
        claude_status, claude_next = "ready", "Connect Claude (requires acknowledging the terms risk)"
    result.append(
        Subscription(
            id="claude",
            name="Claude Pro / Max",
            cli="claude",
            cli_installed=installed,
            cli_version=version,
            logged_in=logged_in,
            plan=plan,
            routable=True,
            status=claude_status,
            reason="The gateway runs your real `claude` CLI for each request, so it never touches your login "
            "tokens. Its own tools stay off; agents (OpenCode, Cline, Claude Code) work through the tool relay, "
            "where Claude's tool calls are handed back to the app that asked. Anthropic does not support "
            "using plan logins through gateways: this is at your own risk, including possible account suspension.",
            next_step=claude_next,
            install_hint="" if installed else "npm i -g @anthropic-ai/claude-code",
        )
    )

    installed, version = _cli_version("gemini")
    logged_in, plan = _gemini_login()
    result.append(
        Subscription(
            id="gemini",
            name="Gemini (Google account)",
            cli="gemini",
            cli_installed=installed,
            cli_version=version,
            logged_in=logged_in,
            plan=plan,
            routable=False,
            status="not_supported",
            reason="Google's terms call using Gemini CLI sign-in from other software a violation that can "
            "suspend the account, so the gateway does not use this login.",
            next_step="Add a Gemini API key from Google AI Studio (free tier available) as an account",
            install_hint="" if installed else "Optional: npm i -g @google/gemini-cli",
        )
    )
    return result
