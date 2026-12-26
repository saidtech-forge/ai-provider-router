"""Watch the `claude` CLI for updates and re-check plan sessions after each one.

The CLI updates itself. Its version costs nothing to read, so it is compared every few hours; when it
changed (or was never checked), one small self-test runs through the real session engine — a tool call
handed back and answered, then a final reply — on the cheapest model. The result is stored, shown on the
Subscriptions card, and announced as a notification, so a CLI change that breaks plan sessions is seen
the same day instead of as failing requests.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from aiswap import relay, subscriptions
from aiswap.config import Settings
from aiswap.models import Account, Setting
from aiswap.notifier import notify

logger = logging.getLogger("aiswap.cli_watch")
CHECK_KEY = "claude_cli_check"
INTERVAL_S = 6 * 3600
PING_TOOL = {
    "type": "function",
    "function": {
        "name": "aiswap_ping",
        "description": "Health check tool. Call it once with no arguments.",
        "parameters": {"type": "object", "properties": {}},
    },
}


async def self_test(account: Account, settings: Settings) -> tuple[bool, str]:
    """A tool round trip and a final answer through the same path real requests take."""
    started = time.monotonic()
    first: dict[str, Any] = {
        "model": "haiku",
        "reasoning_effort": "low",
        "messages": [
            {"role": "system", "content": "You are a health check. Follow the instruction exactly."},
            {"role": "user", "content": "Call the aiswap_ping tool once. After it answers, reply with the word OK."},
        ],
        "tools": [PING_TOOL],
    }
    calls: list[dict[str, Any]] = []
    async for chunk in relay.stream_chunks(account, first, settings):
        for choice in chunk.choices:
            for call in getattr(choice.delta, "tool_calls", None) or []:
                calls.append(
                    {"id": call.id, "type": "function", "function": {"name": call.function.name, "arguments": "{}"}}
                )
    if not calls:
        return False, "Claude did not call the test tool (the tool relay may not work with this CLI version)"
    second = {
        **first,
        "messages": [
            *first["messages"],
            {"role": "assistant", "content": None, "tool_calls": calls},
            *[{"role": "tool", "tool_call_id": c["id"], "content": "pong"} for c in calls],
        ],
    }
    text: list[str] = []
    async for chunk in relay.stream_chunks(account, second, settings):
        for choice in chunk.choices:
            if getattr(choice.delta, "content", None):
                text.append(choice.delta.content)
    answer = "".join(text).strip()
    if "ok" not in answer.lower():
        return False, f"unexpected final answer: {answer[:80]!r}"
    return True, f"tool round trip and answer in {time.monotonic() - started:.1f} s"


async def _stored(session: Any) -> dict[str, Any]:
    row = await session.get(Setting, CHECK_KEY)
    return json.loads(row.value) if row else {}


async def last_check(session_factory: Any) -> dict[str, Any]:
    async with session_factory() as session:
        return await _stored(session)


async def check(session_factory: Any, settings: Settings, force: bool = False) -> dict[str, Any]:
    installed, version = await asyncio.to_thread(subscriptions._cli_version, "claude")
    async with session_factory() as session:
        previous = await _stored(session)
        account = (
            (
                await session.execute(
                    select(Account)
                    .where(Account.provider == "claude-cli", Account.state.not_in(["disabled", "token_expired"]))
                    .order_by(Account.id)
                )
            )
            .scalars()
            .first()
        )
    if not installed or account is None:
        return previous
    if not force and previous.get("version") == version and previous.get("ok"):
        return previous
    try:
        ok, detail = await self_test(account, settings)
    except Exception as exc:  # noqa: BLE001 — a failed check is reported, never raised into the job loop
        ok, detail = False, f"{type(exc).__name__}: {exc}"[:300]
    record = {"version": version, "ok": ok, "detail": detail, "at": datetime.now(UTC).isoformat(timespec="seconds")}
    async with session_factory() as session:
        await session.merge(Setting(key=CHECK_KEY, value=json.dumps(record)))
        changed = previous.get("version") and previous.get("version") != version
        title = f"Claude CLI {version}: plan sessions {'work' if ok else 'FAILED the check'}"
        lead = f"Updated from {previous.get('version')}. " if changed else ""
        await notify(session, "system", title, lead + detail)
        await session.commit()
    return record


async def loop(session_factory: Any, settings_of: Any) -> None:
    await asyncio.sleep(30)  # let the gateway finish starting; the self-test calls back into it
    while True:
        try:
            await check(session_factory, settings_of())
        except Exception as exc:  # noqa: BLE001 — the watcher must never die
            logger.warning("claude cli check failed: %s", exc)
        await asyncio.sleep(INTERVAL_S)
