"""Shared pieces for Claude Pro/Max plan accounts, served by the owner's real, unmodified `claude` CLI.

The gateway never reads or sends the plan's tokens; the CLI signs in and renews by itself. This is outside
what Anthropic supports for gateways, so an account is only created after the owner acknowledges the risk.
The sessions themselves live in `relay` (one live CLI process per conversation, plain and agent requests).
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from pathlib import Path
from typing import Any

from aiswap.engine import UpstreamError
from aiswap.models import Account

PROVIDER = "claude-cli"
ALIASES = ("opus", "sonnet", "haiku")
QUOTA_MARKERS = (
    "usage limit",
    "rate limit",
    "limit reached",
    "weekly limit",
    "hit your",
    "credit balance",
    "quota",
)
AUTH_MARKERS = ("not logged in", "please run /login", "invalid api key", "authentication", "oauth token")


def cli_command() -> list[str]:
    """How to start the CLI; tests replace this with a fake."""
    path = shutil.which("claude")
    if path is None:
        raise UpstreamError("error:ClaudeCliMissing")
    return [path]


def config_dir(account: Account) -> str | None:
    """A separate CLAUDE_CONFIG_DIR per extra account; None means the CLI's default login."""
    meta = json.loads(account.secret_refs or "{}").get("claude_config_dir")
    return str(meta) if meta else None


def saved_token(account: Account) -> str | None:
    """The long-lived token from `claude setup-token`, kept in the OS credential store, if this account has one."""
    from aiswap import secrets  # noqa: PLC0415

    ref = json.loads(account.secret_refs or "{}").get("oauth_access")
    return secrets.get_secret(ref) if ref else None


def _quota(text: str) -> UpstreamError:
    """A plan limit. When the message states its reset ('resets Dec 9, 3am (Asia/Riyadh)'), rest until then."""
    from aiswap.cooldown import seconds_until_reset  # noqa: PLC0415

    seconds = seconds_until_reset(text)
    return UpstreamError("quota", {"retry-after": str(seconds + 60)} if seconds else {})


def _classify(text: str) -> UpstreamError:
    lowered = text.lower()
    if any(marker in lowered for marker in QUOTA_MARKERS):
        return _quota(text)
    if any(marker in lowered for marker in AUTH_MARKERS):
        return UpstreamError("auth")
    return UpstreamError("server_error")


def _chunk(delta: dict[str, Any] | None = None, finish: str | None = None, usage: dict[str, Any] | None = None) -> Any:
    from aiswap.chatgpt import _obj  # noqa: PLC0415 — shared chunk shape

    choices = [{"index": 0, "delta": delta or {}, "finish_reason": finish}] if (delta is not None or finish) else []
    return _obj({"choices": choices, "usage": usage})


def _usage(raw: dict[str, Any]) -> dict[str, Any]:
    prompt = int(raw.get("input_tokens", 0)) + int(raw.get("cache_read_input_tokens", 0) or 0)
    prompt += int(raw.get("cache_creation_input_tokens", 0) or 0)
    completion = int(raw.get("output_tokens", 0))
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": prompt + completion,
        "prompt_tokens_details": {"cached_tokens": int(raw.get("cache_read_input_tokens", 0) or 0)},
        "cache_creation_input_tokens": int(raw.get("cache_creation_input_tokens", 0) or 0),
    }


async def isolation_args(folder: str) -> list[str]:
    """Keep the owner's own Claude Code setup out of gateway runs: no hooks (plugins such as claude-mem
    inject notes through them), and only project settings, whose project is an empty temp folder, so
    user-level plugins, permissions and settings do not load. The login is not a setting and still works."""
    settings_file = os.path.join(folder, "settings.json")
    await asyncio.to_thread(Path(settings_file).write_text, json.dumps({"disableAllHooks": True}), "utf-8")
    return ["--settings", settings_file, "--setting-sources", "project"]


def cli_env(account: Account) -> dict[str, str]:
    """Environment for a CLI run: the plan login only, no loop back here, no personal CLAUDE.md."""
    env = {**os.environ}
    env.pop("ANTHROPIC_API_KEY", None)  # the CLI must use the plan login, never an API key
    env.pop("ANTHROPIC_BASE_URL", None)  # and never loop back into this gateway
    env.pop("ANTHROPIC_AUTH_TOKEN", None)
    # The owner's personal CLAUDE.md / auto memory must not leak into other tools' answers or burn plan usage.
    env["CLAUDE_CODE_DISABLE_CLAUDE_MDS"] = "1"
    env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"  # no telemetry or update checks from gateway runs
    if config_dir(account):
        env["CLAUDE_CONFIG_DIR"] = config_dir(account) or ""
    token = saved_token(account)
    if token:
        env["CLAUDE_CODE_OAUTH_TOKEN"] = token  # a `claude setup-token` profile; takes precedence over the login
    return env
