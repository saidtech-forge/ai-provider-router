"""Tool relay: agent requests (with tools) served by a Claude plan through the owner's real `claude` CLI.

The caller's tools are offered to the CLI as an MCP server hosted by this gateway at a one-time secret
URL. When Claude calls one, the gateway returns that call to the caller (OpenCode, Cline, Claude Code…)
as an ordinary tool call and keeps the CLI process waiting. The caller runs the tool and sends the
result in its next request; the gateway recognises the call id, answers the CLI's pending MCP request,
and streams what Claude does next. The CLI keeps its own built-in tools disabled (`--tools ""`), so
it can only act through the caller's tools, exactly as with an API key.

If no live session matches (expired, gateway restarted), the conversation so far is replayed to a
fresh CLI run as a transcript, so a request never fails just because the relay forgot it.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import secrets as pysecrets
import shutil
import tempfile
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aiswap import claude_cli
from aiswap.config import Settings
from aiswap.engine import UpstreamError
from aiswap.models import Account

SERVER = "aiswap"
PREFIX = f"mcp__{SERVER}__"
IDLE_S = 900  # how long a paused session waits for the caller's tool results
TOOL_TIMEOUT_MS = IDLE_S * 1000
MAX_TURNS = "100"


@dataclass
class PendingCall:
    call_id: str
    name: str
    arguments: str
    result: asyncio.Future[str] | None = None


@dataclass
class Session:
    secret: str
    account_id: int
    tools: list[dict[str, Any]]
    process: asyncio.subprocess.Process | None = None
    events: asyncio.Queue[dict[str, Any] | None] = field(default_factory=asyncio.Queue)
    calls: list[PendingCall] = field(default_factory=list)  # Claude's tool calls not yet answered
    results: dict[str, str] = field(default_factory=dict)  # caller results waiting for the CLI's MCP call
    waiting: dict[str, asyncio.Future[str]] = field(default_factory=dict)  # CLI MCP calls waiting for a result
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    last_used: float = field(default_factory=time.monotonic)
    dirs: list[str] = field(default_factory=list)
    finished: bool = False
    recent: list[str] = field(default_factory=list)  # last raw events, for the failure log
    stderr: str = ""


SESSIONS: dict[str, Session] = {}  # by secret
BY_CALL_ID: dict[str, str] = {}  # tool call id -> session secret


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    return ""


def _canon(arguments: Any) -> str:
    try:
        value = json.loads(arguments) if isinstance(arguments, str) else arguments
    except json.JSONDecodeError:
        return str(arguments)
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def mcp_tools(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """The caller's function tools in MCP form."""
    tools = []
    for tool in payload.get("tools") or []:
        function = tool.get("function") if isinstance(tool, dict) else None
        if not function or not function.get("name"):
            continue
        tools.append(
            {
                "name": function["name"],
                "description": function.get("description") or "",
                "inputSchema": function.get("parameters") or {"type": "object", "properties": {}},
            }
        )
    return tools


_WORKDIR = (
    # OpenCode "Working directory: X", Claude Code "Primary working directory: X"
    re.compile(r"(?im)^[\s\-*]*(?:primary\s+|current\s+)*working\s+directory[^:\n(]*:\s*(.+?)\s*$"),
    # Cline, Roo, Kilo "Current Working Directory (X)"
    re.compile(r"(?i)current\s+working\s+directory\s*\(([^)\n]+)\)"),
)


def client_workdir(system: str) -> str | None:
    """The project folder the caller states in its own system prompt (OpenCode, Claude Code, Cline…)."""
    for pattern in _WORKDIR:
        match = pattern.search(system)
        if match:
            return match.group(1).strip("`'\" ")
    return None


def _with_workdir_note(system: str, conversation: str) -> str:
    """The CLI runs in an empty temp folder and tells the model so; the caller's tools act in the caller's
    project. Say which folder is real so tool calls use the caller's paths."""
    folder = client_workdir(system)
    if not folder:
        return conversation
    return (
        f"[Environment note: the user's project folder is {folder}. Every path in your tool calls refers to "
        "that folder on the user's machine. Ignore any other working directory you may have been told about.]"
        f"\n\n{conversation}"
    )


def transcript(payload: dict[str, Any]) -> tuple[str, str]:
    """(system prompt, conversation) for a fresh run, with earlier tool calls and results written out."""
    system: list[str] = []
    lines: list[str] = []
    messages = payload.get("messages", [])
    for message in messages:
        role, text = message.get("role"), _text(message.get("content"))
        if role in {"system", "developer"}:
            if text:
                system.append(text)
        elif role == "user" and text:
            lines.append(f"[user]\n{text}")
        elif role == "assistant":
            if text:
                lines.append(f"[assistant]\n{text}")
            for call in message.get("tool_calls") or []:
                function = call.get("function", {})
                lines.append(f"[assistant called tool {function.get('name')} with {function.get('arguments', '{}')}]")
        elif role == "tool":
            lines.append(f"[tool result]\n{text}")
    if not lines:
        raise UpstreamError("error:EmptyPrompt")
    system_text = "\n\n".join(system) or "You are a helpful assistant."
    if len(lines) == 1 and lines[0].startswith("[user]\n"):
        return system_text, _with_workdir_note(system_text, lines[0][len("[user]\n") :])
    conversation = (
        "Conversation so far, including tools you already called and their results:\n\n"
        + "\n\n".join(lines)
        + "\n\nContinue as the assistant from here, calling tools when needed."
    )
    return system_text, _with_workdir_note(system_text, conversation)


def _prune() -> None:
    now = time.monotonic()
    for secret, session in list(SESSIONS.items()):
        if session.finished or now - session.last_used > IDLE_S:
            _close(session)
            SESSIONS.pop(secret, None)


def _close(session: Session) -> None:
    session.finished = True
    if session.process is not None and session.process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            session.process.kill()
    for future in session.waiting.values():
        if not future.done():
            future.set_exception(ConnectionError("relay session closed"))
    for call_id in [c for c, s in BY_CALL_ID.items() if s == session.secret]:
        BY_CALL_ID.pop(call_id, None)
    for folder in session.dirs:
        shutil.rmtree(folder, ignore_errors=True)


def find_session(payload: dict[str, Any], account: Account) -> Session | None:
    """The live session whose pending tool calls this request answers."""
    messages = payload.get("messages", [])
    tail = []
    for message in reversed(messages):
        if message.get("role") != "tool":
            break
        tail.append(message)
    for message in tail:
        secret = BY_CALL_ID.get(str(message.get("tool_call_id", "")))
        session = SESSIONS.get(secret or "")
        if session and not session.finished and session.account_id == account.id:
            return session
    return None


def _consume(session: Session, call_id: str) -> None:
    session.calls = [c for c in session.calls if c.call_id != call_id]
    BY_CALL_ID.pop(call_id, None)


def deliver_results(session: Session, payload: dict[str, Any]) -> None:
    """Hand the caller's tool results to the CLI: answer calls already waiting, keep the rest for later."""
    pending = {c.call_id for c in session.calls}
    for message in payload.get("messages", []):
        call_id = str(message.get("tool_call_id", ""))
        if message.get("role") != "tool" or call_id not in pending:
            continue
        text = _text(message.get("content")) or "(no output)"
        future = session.waiting.pop(call_id, None)
        if future is not None and not future.done():
            future.set_result(text)
            _consume(session, call_id)
        else:
            session.results[call_id] = text  # the CLI asks for it later (it fetches results one by one)


async def mcp_call(secret: str, name: str, arguments: dict[str, Any]) -> str:
    """The CLI asks for a tool result: match it to Claude's tool call and return the caller's answer."""
    session = SESSIONS.get(secret)
    if session is None or session.finished:
        raise ConnectionError("unknown relay session")
    key = _canon(arguments)
    free = [c for c in session.calls if c.name == name and c.call_id not in session.waiting]
    match = next((c for c in free if _canon(c.arguments) == key), None) or (free[0] if free else None)
    if match is None:
        raise ConnectionError(f"no pending call for tool {name}")
    if match.call_id in session.results:
        text = session.results.pop(match.call_id)
        _consume(session, match.call_id)
        return text
    future: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    session.waiting[match.call_id] = future
    return await asyncio.wait_for(future, timeout=IDLE_S)


async def _read(session: Session) -> None:
    assert session.process is not None and session.process.stdout is not None  # noqa: S101
    try:
        while True:
            line = await session.process.stdout.readline()
            if not line:
                break
            session.recent = [*session.recent[-39:], line.decode("utf-8", "replace")[:400] + "\n"]
            with contextlib.suppress(json.JSONDecodeError):
                await session.events.put(json.loads(line))
    finally:
        if session.process.stderr is not None:
            with contextlib.suppress(Exception):
                session.stderr = (await asyncio.wait_for(session.process.stderr.read(), timeout=5)).decode(
                    "utf-8", "replace"
                )[-2000:]
        await session.events.put(None)


def _log_failure(session: Session, reason: str) -> None:
    """Keep what the CLI said when a relay session fails (no secrets: prompts are not logged)."""
    from platformdirs import user_data_dir  # noqa: PLC0415

    path = Path(user_data_dir("aiswap", appauthor=False)) / "relay-last-error.log"
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            f"{time.strftime('%Y-%m-%d %H:%M:%S')} reason={reason}\n--- stderr\n{session.stderr}\n--- last events\n"
            + "".join(session.recent),
            encoding="utf-8",
        )


async def _start(account: Account, payload: dict[str, Any], settings: Settings) -> Session:
    system, conversation = transcript(payload)
    session = Session(secret=pysecrets.token_urlsafe(32), account_id=account.id, tools=mcp_tools(payload))
    workdir = tempfile.mkdtemp(prefix="aiswap-relay-")  # stays empty
    promptdir = tempfile.mkdtemp(prefix="aiswap-relay-prompt-")
    session.dirs = [workdir, promptdir]
    system_file = os.path.join(promptdir, "system.txt")
    mcp_file = os.path.join(promptdir, "mcp.json")
    url = f"http://127.0.0.1:{settings.port}/mcp/relay/{session.secret}"
    mcp_config = {"mcpServers": {SERVER: {"type": "http", "url": url, "timeout": TOOL_TIMEOUT_MS}}}
    await asyncio.to_thread(Path(system_file).write_text, system, "utf-8")
    await asyncio.to_thread(Path(mcp_file).write_text, json.dumps(mcp_config), "utf-8")
    args = [
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--include-partial-messages",
        "--tools",
        "",
        "--strict-mcp-config",
        "--mcp-config",
        mcp_file,
        "--allowedTools",
        f"{PREFIX}*",
        "--max-turns",
        MAX_TURNS,
        "--no-session-persistence",
        "--model",
        str(payload.get("model") or "sonnet"),
        "--system-prompt-file",
        system_file,
        *(await claude_cli.isolation_args(promptdir)),
    ]
    env = claude_cli.cli_env(account)
    env["MCP_TOOL_TIMEOUT"] = str(TOOL_TIMEOUT_MS)
    SESSIONS[session.secret] = session
    try:
        session.process = await asyncio.create_subprocess_exec(
            *claude_cli.cli_command(),
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=workdir,
            env=env,
        )
    except OSError as exc:
        _close(session)
        SESSIONS.pop(session.secret, None)
        raise UpstreamError("error:ClaudeCliMissing") from exc
    assert session.process.stdin is not None  # noqa: S101
    session.process.stdin.write(conversation.encode("utf-8"))
    await session.process.stdin.drain()
    session.process.stdin.close()
    asyncio.get_running_loop().create_task(_read(session))
    return session


def _chunk(delta: dict[str, Any] | None = None, finish: str | None = None, usage: dict[str, Any] | None = None) -> Any:
    return claude_cli._chunk(delta, finish, usage)


async def _turn(session: Session, settings: Settings) -> AsyncIterator[Any]:
    """Stream one assistant turn: text, then either tool calls (session pauses) or the final answer."""
    tools: list[dict[str, Any]] = []
    usage: dict[str, int] = {}
    stop_reason: str | None = None
    while True:
        try:
            event = await asyncio.wait_for(session.events.get(), timeout=settings.timeout_idle_s + 60)
        except TimeoutError as exc:
            _close(session)
            raise UpstreamError("timeout") from exc
        if event is None:  # the CLI exited without a result
            _log_failure(session, "cli exited without a result")
            _close(session)
            raise claude_cli._classify(session.stderr)
        session.last_used = time.monotonic()
        kind = event.get("type")
        if kind == "stream_event":
            inner = event.get("event") or {}
            inner_type = inner.get("type")
            if inner_type == "message_start":
                tools, stop_reason = [], None
                start_usage = (inner.get("message") or {}).get("usage") or {}
                usage = {k: int(v) for k, v in start_usage.items() if isinstance(v, int)}
            elif inner_type == "content_block_start":
                block = inner.get("content_block") or {}
                if block.get("type") == "tool_use":
                    tools.append(
                        {
                            "id": block.get("id") or f"toolu_{uuid.uuid4().hex[:24]}",
                            "name": block.get("name", ""),
                            "args": "",
                        }
                    )
            elif inner_type == "content_block_delta":
                delta = inner.get("delta") or {}
                if delta.get("type") == "text_delta" and delta.get("text"):
                    yield _chunk({"content": delta["text"]})
                elif delta.get("type") == "input_json_delta" and tools:
                    tools[-1]["args"] += delta.get("partial_json", "")
            elif inner_type == "message_delta":
                stop_reason = (inner.get("delta") or {}).get("stop_reason") or stop_reason
                for k, v in (inner.get("usage") or {}).items():
                    if isinstance(v, int):
                        usage[k] = v
            elif inner_type == "message_stop" and stop_reason == "tool_use" and tools:
                calls = []
                for index, tool in enumerate(tools):
                    name = tool["name"].removeprefix(PREFIX)
                    arguments = tool["args"] or "{}"
                    session.calls.append(PendingCall(call_id=tool["id"], name=name, arguments=arguments))
                    BY_CALL_ID[tool["id"]] = session.secret
                    calls.append(
                        {
                            "index": index,
                            "id": tool["id"],
                            "type": "function",
                            "function": {"name": name, "arguments": arguments},
                        }
                    )
                yield _chunk({"tool_calls": calls})
                yield _chunk({}, "tool_calls")
                yield _chunk(usage=claude_cli._usage(usage))
                return
        elif kind == "result":
            if event.get("is_error") or event.get("subtype") not in (None, "success"):
                _log_failure(session, f"error result: {event.get('subtype')}")
                _close(session)
                if event.get("api_error_status") == 429:
                    raise claude_cli._quota(str(event.get("result") or ""))
                raise claude_cli._classify(str(event.get("result") or event.get("subtype") or ""))
            _close(session)
            yield _chunk({}, "stop")
            yield _chunk(usage=claude_cli._usage(usage or event.get("usage") or {}))
            return


async def stream_chunks(account: Account, payload: dict[str, Any], settings: Settings) -> AsyncIterator[Any]:
    _prune()
    session = find_session(payload, account)
    if session is not None:
        async with session.lock:
            deliver_results(session, payload)
            async for chunk in _turn(session, settings):
                yield chunk
        return
    session = await _start(account, payload, settings)
    async with session.lock:
        async for chunk in _turn(session, settings):
            yield chunk


async def open_stream(account: Account, payload: dict[str, Any], settings: Settings) -> Any:
    from aiswap.chatgpt import _Primed  # noqa: PLC0415

    rest = stream_chunks(account, payload, settings)
    try:
        first = await asyncio.wait_for(rest.__anext__(), timeout=settings.timeout_first_byte_s + 60)
    except StopAsyncIteration as exc:
        raise UpstreamError("server_error") from exc
    except TimeoutError as exc:
        raise UpstreamError("first_byte") from exc
    return _Primed(first, rest)


async def complete(account: Account, payload: dict[str, Any], settings: Settings) -> Any:
    from aiswap.chatgpt import _obj  # noqa: PLC0415

    text: list[str] = []
    calls: list[dict[str, Any]] = []
    finish = "stop"
    usage: dict[str, Any] | None = None
    async for chunk in stream_chunks(account, payload, settings):
        if chunk.usage is not None:
            usage = chunk.usage.model_dump()
        for choice in chunk.choices:
            delta = choice.delta
            if getattr(delta, "content", None):
                text.append(delta.content)
            for call in getattr(delta, "tool_calls", None) or []:
                calls.append(
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {"name": call.function.name, "arguments": call.function.arguments},
                    }
                )
            if choice.finish_reason:
                finish = choice.finish_reason
    message: dict[str, Any] = {"role": "assistant", "content": "".join(text) or None}
    if calls:
        message["tool_calls"] = calls
    return _obj(
        {
            "id": f"chatcmpl-{uuid.uuid4().hex}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": payload.get("model"),
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
            "usage": usage,
        }
    )


# ---- MCP endpoint (JSON-RPC over HTTP, the CLI is the only client) -------------------------------


async def handle_mcp(secret: str, message: dict[str, Any]) -> dict[str, Any] | None:
    """One JSON-RPC message from the CLI; None for notifications."""
    method = message.get("method")
    msg_id = message.get("id")
    session = SESSIONS.get(secret)
    if msg_id is None:  # notification (initialized, cancelled…)
        return None
    if session is None or session.finished:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32001, "message": "unknown relay session"}}
    session.last_used = time.monotonic()
    if method == "initialize":
        version = (message.get("params") or {}).get("protocolVersion") or "2025-06-18"
        result: dict[str, Any] = {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "aiswap-relay", "version": "1"},
        }
    elif method == "tools/list":
        result = {"tools": session.tools}
    elif method == "tools/call":
        params = message.get("params") or {}
        try:
            text = await mcp_call(secret, str(params.get("name", "")), params.get("arguments") or {})
            result = {"content": [{"type": "text", "text": text}], "isError": False}
        except (ConnectionError, TimeoutError) as exc:
            result = {"content": [{"type": "text", "text": f"tool unavailable: {exc}"}], "isError": True}
    elif method == "ping":
        result = {}
    else:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": f"unknown method {method}"}}
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}
