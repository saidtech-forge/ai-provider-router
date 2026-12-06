"""Claude Pro/Max plan usage by running the owner's real, unmodified `claude` CLI per request.

The gateway never reads or sends the plan's tokens; the CLI signs in and renews by itself. This is
outside what Anthropic supports for gateways, so an account is only created after the owner
acknowledges the terms risk.

Safety: every run disables all built-in tools (`--tools ""`) and MCP tools, allows one turn, keeps
no session on disk, and runs in an empty directory, so a request can never make Claude read or
change files. This module serves plain requests; requests with tools go through `relay`, which
offers the caller's tools to the CLI and hands Claude's tool calls back to the caller.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import tempfile
import time
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from aiswap.config import Settings
from aiswap.engine import UpstreamError
from aiswap.models import Account

PROVIDER = "claude-cli"
MAX_PARALLEL = 2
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

_semaphores: dict[int, asyncio.Semaphore] = {}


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


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    return ""


def build_prompt(payload: dict[str, Any]) -> tuple[str, str]:
    """(system prompt, conversation text). Earlier turns are replayed as a labelled transcript."""
    if payload.get("tools"):
        raise UpstreamError("error:ToolsNotSupportedByPlanAccount")
    system: list[str] = []
    turns: list[tuple[str, str]] = []
    for message in payload.get("messages", []):
        role, text = message.get("role"), _text(message.get("content"))
        if role in {"system", "developer"}:
            if text:
                system.append(text)
        elif role in {"user", "assistant"} and text:
            turns.append((role, text))
    if not turns:
        raise UpstreamError("error:EmptyPrompt")
    if len(turns) == 1:
        conversation = turns[0][1]
    else:
        history = "\n\n".join(f"[{role}]\n{text}" for role, text in turns[:-1])
        conversation = (
            "Conversation so far:\n\n" + history + "\n\n"
            "Reply to the last user message below as the assistant.\n\n[user]\n" + turns[-1][1]
        )
    return "\n\n".join(system) or "You are a helpful assistant.", conversation


def build_args(model: str, system_file: str) -> list[str]:
    """The system prompt goes in a file: on Windows `claude` is a .CMD shim, and cmd.exe caps the command
    line at 8191 characters and mangles quotes, % and newlines (Claude Code's own prompt exceeds that)."""
    return [
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--include-partial-messages",
        "--tools",
        "",
        "--disallowedTools",
        "mcp__*",
        "--max-turns",
        "1",
        "--no-session-persistence",
        "--model",
        model,
        "--system-prompt-file",
        system_file,
    ]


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
    if config_dir(account):
        env["CLAUDE_CONFIG_DIR"] = config_dir(account) or ""
    token = saved_token(account)
    if token:
        env["CLAUDE_CODE_OAUTH_TOKEN"] = token  # a `claude setup-token` profile; takes precedence over the login
    return env


async def stream_chunks(account: Account, payload: dict[str, Any], settings: Settings) -> AsyncIterator[Any]:
    system, conversation = build_prompt(payload)
    model = str(payload.get("model", "")) or "sonnet"
    env = cli_env(account)
    semaphore = _semaphores.setdefault(account.id, asyncio.Semaphore(MAX_PARALLEL))
    async with semaphore:
        workdir = tempfile.mkdtemp(prefix="aiswap-claude-")  # stays empty: nothing for the CLI to find
        promptdir = tempfile.mkdtemp(prefix="aiswap-claude-prompt-")
        system_file = os.path.join(promptdir, "system.txt")
        await asyncio.to_thread(Path(system_file).write_text, system, "utf-8")
        try:
            try:
                process = await asyncio.create_subprocess_exec(
                    *cli_command(),
                    *build_args(model, system_file),
                    *(await isolation_args(promptdir)),
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=workdir,
                    env=env,
                )
            except OSError as exc:
                raise UpstreamError("error:ClaudeCliMissing") from exc
            assert process.stdin is not None and process.stdout is not None  # noqa: S101 — pipes requested above
            process.stdin.write(conversation.encode("utf-8"))
            await process.stdin.drain()
            process.stdin.close()
            streamed = False
            finished = False
            try:
                while True:
                    line = await asyncio.wait_for(process.stdout.readline(), timeout=settings.timeout_idle_s + 30)
                    if not line:
                        break
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    kind = event.get("type")
                    if kind == "stream_event":
                        inner = event.get("event") or {}
                        delta = inner.get("delta") or {}
                        if inner.get("type") == "content_block_delta" and delta.get("type") == "text_delta":
                            streamed = True
                            yield _chunk({"content": delta.get("text", "")})
                    elif kind == "assistant" and not streamed:
                        text = _text((event.get("message") or {}).get("content"))
                        if text:
                            streamed = True
                            yield _chunk({"content": text})
                    elif kind == "result":
                        if event.get("is_error") or event.get("subtype") not in (None, "success"):
                            if event.get("api_error_status") == 429:  # plan limit (5-hour or weekly)
                                raise _quota(str(event.get("result") or ""))
                            raise _classify(str(event.get("result") or event.get("subtype") or ""))
                        finished = True
                        yield _chunk({}, "stop")
                        yield _chunk(usage=_usage(event.get("usage") or {}))
                        break
            except TimeoutError as exc:
                raise UpstreamError("timeout") from exc
            finally:
                if process.returncode is None:
                    with contextlib.suppress(ProcessLookupError):
                        process.kill()
                stderr = b""
                if process.stderr is not None:
                    with contextlib.suppress(Exception):
                        stderr = await asyncio.wait_for(process.stderr.read(), timeout=5)
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(process.wait(), timeout=10)
            if not finished:
                raise _classify(stderr.decode("utf-8", "replace"))
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
            shutil.rmtree(promptdir, ignore_errors=True)


async def open_stream(account: Account, payload: dict[str, Any], settings: Settings) -> Any:
    from aiswap.chatgpt import _Primed  # noqa: PLC0415

    rest = stream_chunks(account, payload, settings)
    try:
        first = await asyncio.wait_for(rest.__anext__(), timeout=settings.timeout_first_byte_s + 30)
    except StopAsyncIteration as exc:
        raise UpstreamError("server_error") from exc
    except TimeoutError as exc:
        raise UpstreamError("first_byte") from exc
    return _Primed(first, rest)


async def complete(account: Account, payload: dict[str, Any], settings: Settings) -> Any:
    from aiswap.chatgpt import _obj  # noqa: PLC0415

    text: list[str] = []
    usage: dict[str, Any] | None = None
    async for chunk in stream_chunks(account, payload, settings):
        if chunk.usage is not None:
            usage = chunk.usage.model_dump()
        for choice in chunk.choices:
            if getattr(choice.delta, "content", None):
                text.append(choice.delta.content)
    return _obj(
        {
            "id": f"chatcmpl-{uuid.uuid4().hex}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": payload.get("model"),
            "choices": [
                {"index": 0, "message": {"role": "assistant", "content": "".join(text)}, "finish_reason": "stop"}
            ],
            "usage": usage,
        }
    )
