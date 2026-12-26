"""Shared pieces for ChatGPT plan accounts served by the owner's real, unmodified `codex` CLI.

The gateway holds no OpenAI credential at all: each account gets its own `CODEX_HOME` folder
under the gateway's data dir, the owner signs in there once (`codex login --device-auth`), and
the CLI keeps and renews the login the way it does anywhere else. OpenAI sees genuine Codex CLI
traffic and the sessions live in `codex_relay` (one exec process per turn, `exec resume`
between turns). A `codex` account exists only after the owner acknowledges the risk, like the
Claude plan flow.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from aiswap.engine import UpstreamError
from aiswap.models import Account

PROVIDER = "codex"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
QUOTA_MARKERS = ("usage limit", "rate limit", "limit reached", "hit your", "quota", "upgrade to")
AUTH_MARKERS = ("not logged in", "please log in", "unauthorized", "invalid api key", "authentication")

# What a ChatGPT plan serves through Codex; catalog refresh rows replace these ids as learned.
PLAN_MODELS = ("gpt-5.6-luna", "gpt-5.6-luna-900k", "gpt-6-luna", "gpt-6-luna-900k")


def cli_command() -> list[str]:
    """How to start the CLI; tests replace this with a fake."""
    path = shutil.which("codex")
    if path is None:
        raise UpstreamError("error:CodexCliMissing")
    return [path]


def homes_root() -> Path:
    from platformdirs import user_data_dir  # noqa: PLC0415

    return Path(user_data_dir("aiswap", appauthor=False)) / "codex-homes"


def home_dir(account: Account) -> str:
    """This account's own CODEX_HOME; created on connect, kept until the account is removed."""
    refs = json.loads(account.secret_refs or "{}")
    if refs.get("codex_home"):
        return str(refs["codex_home"])
    folder = homes_root() / str(account.id)
    folder.mkdir(parents=True, exist_ok=True)
    refs["codex_home"] = str(folder)
    account.secret_refs = json.dumps(refs)
    return str(folder)


def cli_env(account: Account) -> dict[str, str]:
    """Environment for a CLI run: the account's own login only, no keys, no update pings."""
    env = {**os.environ}
    env.pop("OPENAI_API_KEY", None)  # the CLI must use the plan login, never a key
    env["CODEX_HOME"] = home_dir(account)
    env["CODEX_DISABLE_UPDATE_CHECK"] = "1"
    return env


def login_status(account: Account) -> tuple[bool, str]:
    """`codex login status` inside the account's home; the CLI reports in one line."""
    try:
        result = subprocess.run(  # noqa: S603 - fixed exe path, no untrusted input
            [*cli_command(), "login", "status"],
            env=cli_env(account), capture_output=True, text=True, encoding="utf-8",
            timeout=30, creationflags=NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False, "codex did not answer"
    text = ((result.stdout or "") + (result.stderr or "")).strip()
    if "logged in using chatgpt" in text.lower():
        return True, text.splitlines()[-1] if text else "logged in"
    if "logged in" in text.lower():
        return True, text.splitlines()[-1] if text else "logged in"
    return False, text.splitlines()[-1] if text else "not logged in"


def login_hint(account: Account) -> str:
    return (
        f"not signed in: run this once and follow the browser prompt\n"
        f"  set CODEX_HOME={home_dir(account)}\n  codex login --device-auth"
    )


def _quota(text: str) -> UpstreamError:
    from aiswap.cooldown import seconds_until_reset  # noqa: PLC0415

    seconds = seconds_until_reset(text)
    return UpstreamError("quota", {"retry-after": str(seconds + 60)} if seconds else {})


def classify(text: str) -> UpstreamError:
    lowered = text.lower()
    if any(marker in lowered for marker in QUOTA_MARKERS):
        return _quota(text)
    if any(marker in lowered for marker in AUTH_MARKERS):
        return UpstreamError("auth")
    return UpstreamError("server_error")


def usage(raw: dict[str, Any]) -> dict[str, Any]:
    prompt = int(raw.get("input_tokens", 0))
    cached = int(raw.get("cached_input_tokens", 0) or 0)
    output = int(raw.get("output_tokens", 0))
    return {
        "prompt_tokens": prompt,
        "completion_tokens": output,
        "total_tokens": prompt + output,
        "prompt_tokens_details": {"cached_tokens": cached},
    }


def effort(payload: dict[str, Any]) -> str | None:
    raw = str(payload.get("reasoning_effort") or "").lower()
    return raw if raw in {"minimal", "low", "medium", "high"} else None


def plan_models() -> list[dict[str, Any]]:
    return [{"id": model_id} for model_id in PLAN_MODELS]


def _chunk(
    delta: dict[str, Any] | None = None, finish: str | None = None, usage_data: dict[str, Any] | None = None
) -> Any:
    from aiswap.claude_cli import _chunk as claude_chunk  # noqa: PLC0415 — shared chunk shape

    return claude_chunk(delta, finish, usage_data)
