"""Claude plan sessions: every request for a Claude plan account, served by the owner's real `claude` CLI.

One live CLI process per conversation, fed through `--input-format stream-json`:
- the next user message of a conversation goes into the same process (no replay, the CLI's prompt cache
  keeps working);
- the caller's tools are offered to the CLI as an MCP server hosted by this gateway at a one-time secret
  URL; when Claude calls one, the call is returned to the caller (OpenCode, Cline, Claude Code…) as an
  ordinary tool call while the CLI waits, and the caller's result resumes it;
- images in user messages reach Claude; thinking comes back as reasoning; the caller's effort setting
  becomes `--effort`; Claude's own web search and fetch can be allowed (they cannot touch files);
- plan usage (`rate_limit_event`) is recorded per account;
- one spare process per conversation shape is kept ready, so a new conversation skips the start-up.

When no live session matches (expired, gateway restarted, an earlier message edited), the conversation is
replayed to a fresh process as a transcript, so a request never fails because a session was forgotten.
The gateway never reads or sends the plan's login.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import re
import secrets as pysecrets
import shutil
import subprocess
import tempfile
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aiswap import claude_cli, plan_usage
from aiswap.config import Settings
from aiswap.engine import UpstreamError
from aiswap.models import Account

SERVER = "aiswap"
PREFIX = f"mcp__{SERVER}__"
WEB_TOOLS = ("WebSearch", "WebFetch")
IDLE_S = 900  # a session waits this long for the caller's next message or tool results
TOOL_TIMEOUT_MS = IDLE_S * 1000
MAX_TURNS = "100"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # the windowless exe must not flash consoles
MAX_LINE_BYTES = 64 * 1024 * 1024  # one stream-json line carries a whole tool result; asyncio stops at 64 KiB
MAX_PROCESSES_PER_ACCOUNT = 6
EFFORTS = {"low", "medium", "high", "xhigh", "max"}
EFFORT_ALIASES = {"minimal": "low", "none": None}

# Models the CLI reported (an alias resolved to a full id) that the catalogue may not list yet.
LEARNED: set[tuple[int, str]] = set()


@dataclass
class PendingCall:
    call_id: str
    name: str
    arguments: str


@dataclass
class Session:
    secret: str
    account_id: int
    shape: tuple[Any, ...]
    tools: list[dict[str, Any]]
    spare: bool = False
    process: asyncio.subprocess.Process | None = None
    events: asyncio.Queue[dict[str, Any] | None] = field(default_factory=asyncio.Queue)
    calls: list[PendingCall] = field(default_factory=list)  # Claude's tool calls not yet answered
    results: dict[str, str] = field(default_factory=dict)  # caller results waiting for the CLI's MCP call
    waiting: dict[str, asyncio.Future[str]] = field(default_factory=dict)  # CLI MCP calls waiting for a result
    user_fps: list[str] = field(default_factory=list)  # fingerprints of the user messages already sent
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    last_used: float = field(default_factory=time.monotonic)
    dirs: list[str] = field(default_factory=list)
    finished: bool = False
    recent: list[str] = field(default_factory=list)  # last raw events, for the failure log
    stderr: str = ""

    def alive(self) -> bool:
        return not self.finished and self.process is not None and self.process.returncode is None


SESSIONS: dict[str, Session] = {}  # by secret (live and spare)
BY_CALL_ID: dict[str, str] = {}  # tool call id -> session secret


# ---- request reading ---------------------------------------------------------------------------


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    return ""


def _images(content: Any) -> list[dict[str, Any]]:
    """OpenAI image parts → Anthropic image blocks (base64 data URLs or plain URLs)."""
    blocks: list[dict[str, Any]] = []
    for part in content if isinstance(content, list) else []:
        if not isinstance(part, dict) or part.get("type") != "image_url":
            continue
        image = part.get("image_url")
        url = str(image.get("url") if isinstance(image, dict) else image or "")
        match = re.match(r"data:([^;]+);base64,(.*)", url, re.DOTALL)
        if match:
            blocks.append({"type": "image", "source": {"type": "base64", "media_type": match[1], "data": match[2]}})
        elif url.startswith(("http://", "https://")):
            blocks.append({"type": "image", "source": {"type": "url", "url": url}})
    return blocks


def _fingerprint(message: dict[str, Any]) -> str:
    content = message.get("content")
    digest = hashlib.sha256(_text(content).encode("utf-8"))
    for image in _images(content):
        digest.update(json.dumps(image["source"], sort_keys=True).encode())
    return digest.hexdigest()[:16]


def _user_fps(payload: dict[str, Any]) -> list[str]:
    return [_fingerprint(m) for m in payload.get("messages", []) if m.get("role") == "user"]


def _system(payload: dict[str, Any]) -> str:
    parts = [_text(m.get("content")) for m in payload.get("messages", []) if m.get("role") in {"system", "developer"}]
    return "\n\n".join(p for p in parts if p) or "You are a helpful assistant."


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


def effort(payload: dict[str, Any]) -> str | None:
    """The caller's reasoning effort as a CLI `--effort` level, None to leave the CLI's default."""
    raw = str(payload.get("reasoning_effort") or "").lower()
    value = EFFORT_ALIASES.get(raw, raw)
    return value if value in EFFORTS else None


def shape(account: Account, payload: dict[str, Any], settings: Settings) -> tuple[Any, ...]:
    """What a CLI process is fixed to at start: a session can only continue a request of the same shape."""
    tools = json.dumps(mcp_tools(payload), sort_keys=True)
    return (
        account.id,
        str(payload.get("model") or "sonnet"),
        effort(payload),
        hashlib.sha256(tools.encode()).hexdigest()[:16],
        hashlib.sha256(_system(payload).encode()).hexdigest()[:16],
        bool(settings.plan_web_tools),
    )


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


def _workdir_note(system: str) -> str:
    """The CLI runs in an empty temp folder and tells the model so; the caller's tools act in the caller's
    project. Say which folder is real so tool calls use the caller's paths."""
    folder = client_workdir(system)
    if not folder:
        return ""
    return (
        f"[Environment note: the user's project folder is {folder}. Every path in your tool calls refers to "
        "that folder on the user's machine. Ignore any other working directory you may have been told about.]\n\n"
    )


def transcript(payload: dict[str, Any]) -> tuple[str, str]:
    """(system prompt, first message text) for a fresh process: the last user message as is when it is the
    whole conversation, otherwise the conversation so far written out, tool calls and results included."""
    system = _system(payload)
    lines: list[str] = []
    for message in payload.get("messages", []):
        role, text = message.get("role"), _text(message.get("content"))
        if role == "user" and (text or _images(message.get("content"))):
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
    if len(lines) == 1 and lines[0].startswith("[user]\n"):
        return system, _workdir_note(system) + lines[0][len("[user]\n") :]
    conversation = (
        "Conversation so far, including tools you already called and their results:\n\n"
        + "\n\n".join(lines)
        + "\n\nContinue as the assistant from here, calling tools when needed."
    )
    return system, _workdir_note(system) + conversation


def _last_user(payload: dict[str, Any]) -> dict[str, Any] | None:
    messages = payload.get("messages", [])
    return messages[-1] if messages and messages[-1].get("role") == "user" else None


def _tail(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Messages after the last assistant message (tool results and any user text sent with them)."""
    messages = payload.get("messages", [])
    for index in range(len(messages) - 1, -1, -1):
        if messages[index].get("role") == "assistant":
            return messages[index + 1 :]
    return []


# ---- session bookkeeping ---------------------------------------------------------------------------


def _close(session: Session) -> None:
    session.finished = True
    if session.process is not None and session.process.returncode is None:
        if session.process.stdin is not None:
            with contextlib.suppress(Exception):
                session.process.stdin.close()
        with contextlib.suppress(ProcessLookupError):
            session.process.kill()
    transport = getattr(session.process, "_transport", None)
    if transport is not None:  # release the pipes now instead of at garbage collection
        with contextlib.suppress(Exception):
            transport.close()
    for future in session.waiting.values():
        if not future.done():
            future.set_exception(ConnectionError("relay session closed"))
    for call_id in [c for c, s in BY_CALL_ID.items() if s == session.secret]:
        BY_CALL_ID.pop(call_id, None)
    for folder in session.dirs:
        shutil.rmtree(folder, ignore_errors=True)
    SESSIONS.pop(session.secret, None)


def _prune() -> None:
    now = time.monotonic()
    for session in list(SESSIONS.values()):
        if not session.lock.locked() and (not session.alive() or now - session.last_used > IDLE_S):
            _close(session)


def _make_room(account_id: int) -> None:
    """At most MAX_PROCESSES_PER_ACCOUNT processes per account: close the least recently used idle ones."""
    mine = [s for s in SESSIONS.values() if s.account_id == account_id]
    idle = sorted((s for s in mine if not s.lock.locked()), key=lambda s: (not s.spare, s.last_used))
    for session in idle[: max(0, len(mine) - MAX_PROCESSES_PER_ACCOUNT + 1)]:
        _close(session)


def _session_for_tool_results(payload: dict[str, Any], account: Account) -> Session | None:
    for message in _tail(payload):
        if message.get("role") != "tool":
            continue
        session = SESSIONS.get(BY_CALL_ID.get(str(message.get("tool_call_id", ""))) or "")
        if session and session.alive() and session.account_id == account.id:
            return session
    return None


def _session_for_next_message(payload: dict[str, Any], account: Account, settings: Settings) -> Session | None:
    fps, wanted = _user_fps(payload), shape(account, payload, settings)
    for session in SESSIONS.values():
        if (
            not session.spare
            and session.alive()
            and not session.lock.locked()
            and not session.calls
            and session.shape == wanted
            and session.user_fps == fps[:-1]
        ):
            return session
    return None


def _close_superseded(payload: dict[str, Any], account: Account, settings: Settings) -> None:
    """A conversation that restarts from an edited or abandoned point leaves its old process behind."""
    fps, wanted = _user_fps(payload), shape(account, payload, settings)
    for session in list(SESSIONS.values()):
        if (
            not session.spare
            and not session.lock.locked()
            and session.shape == wanted
            and session.user_fps
            and fps[: len(session.user_fps)] == session.user_fps
        ):
            _close(session)


def deliver_results(session: Session, payload: dict[str, Any]) -> None:
    """Hand the caller's tool results to the CLI. User text sent with them (Claude Code adds reminders next to
    tool results) is appended to the last result so Claude still sees it."""
    tail = _tail(payload)
    extra = "\n\n".join(_text(m.get("content")) for m in tail if m.get("role") == "user" and _text(m.get("content")))
    pending = {c.call_id for c in session.calls}
    results = [m for m in tail if m.get("role") == "tool" and str(m.get("tool_call_id", "")) in pending]
    for index, message in enumerate(results):
        call_id = str(message.get("tool_call_id", ""))
        text = _text(message.get("content")) or "(no output)"
        if extra and index == len(results) - 1:
            text = f"{text}\n\n{extra}"
        future = session.waiting.pop(call_id, None)
        if future is not None and not future.done():
            future.set_result(text)
            _consume(session, call_id)
        else:
            session.results[call_id] = text  # the CLI asks for it later (it fetches results one by one)


def _consume(session: Session, call_id: str) -> None:
    session.calls = [c for c in session.calls if c.call_id != call_id]
    BY_CALL_ID.pop(call_id, None)


async def mcp_call(secret: str, name: str, arguments: dict[str, Any]) -> str:
    """The CLI asks for a tool result: match it to Claude's tool call and return the caller's answer."""
    session = SESSIONS.get(secret)
    if session is None or session.finished:
        raise ConnectionError("unknown relay session")
    key = _canon(arguments)
    while not session.finished:
        free = [c for c in session.calls if c.name == name and c.call_id not in session.waiting]
        match = next((c for c in free if _canon(c.arguments) == key), None) or (free[0] if free else None)
        if match is not None:
            break
        # The CLI runs a tool as soon as its block is complete, while Claude may still be writing the next one;
        # the calls are registered when the message ends, so wait as long as the turn is running.
        if not session.lock.locked():
            raise ConnectionError(f"no pending call for tool {name}")
        await asyncio.sleep(0.05)
    else:
        raise ConnectionError("relay session closed")
    if match.call_id in session.results:
        text = session.results.pop(match.call_id)
        _consume(session, match.call_id)
        return text
    future: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    session.waiting[match.call_id] = future
    return await asyncio.wait_for(future, timeout=IDLE_S)


# ---- processes ---------------------------------------------------------------------------------------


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
    """Keep what the CLI said when a session fails (prompts are not logged)."""
    from platformdirs import user_data_dir  # noqa: PLC0415

    path = Path(user_data_dir("aiswap", appauthor=False)) / "relay-last-error.log"
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            f"{time.strftime('%Y-%m-%d %H:%M:%S')} reason={reason}\n--- stderr\n{session.stderr}\n--- last events\n"
            + "".join(session.recent),
            encoding="utf-8",
        )


async def _spawn(
    account: Account, payload: dict[str, Any], settings: Settings, spare: bool, memory_block: str = ""
) -> Session:
    session = Session(
        secret=pysecrets.token_urlsafe(32),
        account_id=account.id,
        shape=shape(account, payload, settings),
        tools=mcp_tools(payload),
        spare=spare,
    )
    workdir = tempfile.mkdtemp(prefix="aiswap-relay-")  # stays empty
    promptdir = tempfile.mkdtemp(prefix="aiswap-relay-prompt-")
    session.dirs = [workdir, promptdir]
    system_file = os.path.join(promptdir, "system.txt")
    system_text = _system(payload) + (f"\n\n{memory_block}" if memory_block else "")
    await asyncio.to_thread(Path(system_file).write_text, system_text, "utf-8")
    builtin = list(WEB_TOOLS) if settings.plan_web_tools else []
    allowed = list(builtin)
    args = [
        "-p",
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--verbose",
        "--include-partial-messages",
        "--tools",
        ",".join(builtin),
        "--strict-mcp-config",
        "--max-turns",
        MAX_TURNS,
        "--no-session-persistence",
        "--model",
        str(payload.get("model") or "sonnet"),
        "--system-prompt-file",
        system_file,
        *(await claude_cli.isolation_args(promptdir)),
    ]
    if session.tools or settings.memory_enabled:  # memory tools ride even when the caller sends none
        mcp_file = os.path.join(promptdir, "mcp.json")
        url = f"http://127.0.0.1:{settings.port}/mcp/relay/{session.secret}"
        config = {"mcpServers": {SERVER: {"type": "http", "url": url, "timeout": TOOL_TIMEOUT_MS}}}
        await asyncio.to_thread(Path(mcp_file).write_text, json.dumps(config), "utf-8")
        args += ["--mcp-config", mcp_file]
        allowed.append(f"{PREFIX}*")
        if settings.memory_enabled:
            allowed.append("memory_*")
    if allowed:
        args += ["--allowedTools", ",".join(allowed)]
    level = effort(payload)
    if level:
        args += ["--effort", level]
    env = claude_cli.cli_env(account)
    env["MCP_TOOL_TIMEOUT"] = str(TOOL_TIMEOUT_MS)
    _make_room(account.id)
    SESSIONS[session.secret] = session
    try:
        session.process = await asyncio.create_subprocess_exec(
            *claude_cli.cli_command(),
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        creationflags=NO_WINDOW,
            cwd=workdir,
            env=env,
            limit=MAX_LINE_BYTES,
        )
    except OSError as exc:
        _close(session)
        raise UpstreamError("error:ClaudeCliMissing") from exc
    asyncio.get_running_loop().create_task(_read(session))
    return session


async def _send(session: Session, text: str, images: list[dict[str, Any]]) -> None:
    assert session.process is not None and session.process.stdin is not None  # noqa: S101
    content: list[dict[str, Any]] = [*images, {"type": "text", "text": text or "(see attached)"}]
    message = {"type": "user", "message": {"role": "user", "content": content}, "parent_tool_use_id": None}
    session.process.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
    await session.process.stdin.drain()
    session.last_used = time.monotonic()


def _take_spare(wanted: tuple[Any, ...]) -> Session | None:
    for session in SESSIONS.values():
        if session.spare and session.shape == wanted and session.alive() and not session.lock.locked():
            session.spare = False
            return session
    return None


async def _keep_spare(account: Account, payload: dict[str, Any], settings: Settings, memory_block: str = "") -> None:
    """Start one spare process for this conversation shape, so the next new conversation skips the start-up."""
    wanted = shape(account, payload, settings)
    if any(s.spare and s.shape == wanted and s.alive() for s in SESSIONS.values()):
        return
    with contextlib.suppress(Exception):
        await _spawn(account, payload, settings, spare=True, memory_block=memory_block)


# ---- turns -----------------------------------------------------------------------------------------


def _chunk(delta: dict[str, Any] | None = None, finish: str | None = None, usage: dict[str, Any] | None = None) -> Any:
    return claude_cli._chunk(delta, finish, usage)


def _blocked(session: Session, event: dict[str, Any]) -> UpstreamError:
    seconds = plan_usage.seconds_until_reset_if_blocked(session.account_id)
    if event.get("api_error_status") == 429 or seconds is not None:
        if seconds:
            return UpstreamError("quota", {"retry-after": str(seconds + 60)})
        return claude_cli._quota(str(event.get("result") or ""))
    return claude_cli._classify(str(event.get("result") or event.get("subtype") or ""))


async def _turn(session: Session, settings: Settings) -> AsyncIterator[Any]:
    """Stream one assistant turn: text and thinking, then either the caller's tool calls (the session pauses)
    or the end of the turn (the session stays ready for the next message)."""
    calls: list[dict[str, Any]] = []
    stop_reason: str | None = None
    usage: dict[str, Any] = {}
    while True:
        try:
            event = await asyncio.wait_for(session.events.get(), timeout=settings.timeout_idle_s + 60)
        except TimeoutError as exc:
            _close(session)
            raise UpstreamError("timeout") from exc
        if event is None:  # the CLI exited
            _log_failure(session, "cli exited without a result")
            _close(session)
            raise claude_cli._classify(session.stderr)
        session.last_used = time.monotonic()
        kind = event.get("type")
        if kind == "rate_limit_event":
            plan_usage.record(session.account_id, event.get("rate_limit_info") or {})
        elif kind == "system" and event.get("subtype") == "init" and event.get("model"):
            LEARNED.add((session.account_id, str(event["model"])))
        elif kind == "stream_event":
            inner = event.get("event") or {}
            inner_type = inner.get("type")
            if inner_type == "message_start":
                calls, stop_reason = [], None
            elif inner_type == "content_block_start":
                block = inner.get("content_block") or {}
                if block.get("type") == "tool_use":
                    calls.append(
                        {
                            "id": block.get("id") or f"toolu_{uuid.uuid4().hex[:24]}",
                            "name": block.get("name", ""),
                            "args": "",
                        }
                    )
            elif inner_type == "content_block_delta":
                delta = inner.get("delta") or {}
                delta_type = delta.get("type")
                if delta_type == "text_delta" and delta.get("text"):
                    yield _chunk({"content": delta["text"]})
                elif delta_type == "thinking_delta" and delta.get("thinking"):
                    yield _chunk({"reasoning_content": delta["thinking"]})
                elif delta_type == "signature_delta" and delta.get("signature"):
                    yield _chunk({"reasoning_signature": delta["signature"]})
                elif delta_type == "input_json_delta" and calls:
                    calls[-1]["args"] += delta.get("partial_json", "")
            elif inner_type == "message_delta":
                stop_reason = (inner.get("delta") or {}).get("stop_reason") or stop_reason
            elif inner_type == "message_stop" and stop_reason == "tool_use":
                # Only the caller's tools end the turn; Claude's own web tools run inside the CLI.
                mine = [
                    c
                    for c in calls
                    if c["name"].startswith(PREFIX) and not c["name"][len(PREFIX) :].startswith("memory_")
                ]
                if mine:
                    out = []
                    for index, call in enumerate(mine):
                        name, arguments = call["name"].removeprefix(PREFIX), call["args"] or "{}"
                        session.calls.append(PendingCall(call_id=call["id"], name=name, arguments=arguments))
                        BY_CALL_ID[call["id"]] = session.secret
                        out.append(
                            {
                                "index": index,
                                "id": call["id"],
                                "type": "function",
                                "function": {"name": name, "arguments": arguments},
                            }
                        )
                    yield _chunk({"tool_calls": out})
                    yield _chunk({}, "tool_calls")
                    yield _chunk(usage=claude_cli._usage(usage or {}))
                    return
        elif kind == "assistant":
            message_usage = (event.get("message") or {}).get("usage")
            if isinstance(message_usage, dict):
                usage = message_usage
        elif kind == "result":
            if event.get("is_error") or event.get("subtype") not in (None, "success"):
                _log_failure(session, f"error result: {event.get('subtype')}")
                _close(session)
                raise _blocked(session, event)
            yield _chunk({}, "stop")
            yield _chunk(usage=claude_cli._usage(event.get("usage") or usage or {}))
            return


async def stream_chunks(
    account: Account, payload: dict[str, Any], settings: Settings, memory_block: str = ""
) -> AsyncIterator[Any]:
    _prune()
    fps = _user_fps(payload)
    session = _session_for_tool_results(payload, account)
    if session is not None:
        async with session.lock:
            deliver_results(session, payload)
            session.user_fps = fps
            async for chunk in _turn(session, settings):
                yield chunk
        return
    last = _last_user(payload)
    session = _session_for_next_message(payload, account, settings) if last is not None else None
    if session is not None:
        async with session.lock:
            assert last is not None  # noqa: S101
            await _send(session, _text(last.get("content")), _images(last.get("content")))
            session.user_fps = fps
            async for chunk in _turn(session, settings):
                yield chunk
        return
    _close_superseded(payload, account, settings)
    session = _take_spare(shape(account, payload, settings)) or await _spawn(
        account, payload, settings, spare=False, memory_block=memory_block
    )
    async with session.lock:
        _system_text, first = transcript(payload)
        await _send(session, first, _images(last.get("content")) if last else [])
        session.user_fps = fps
        asyncio.get_running_loop().create_task(_keep_spare(account, payload, settings, memory_block))
        async for chunk in _turn(session, settings):
            yield chunk


async def open_stream(account: Account, payload: dict[str, Any], settings: Settings, memory_block: str = "") -> Any:
    from aiswap.chatgpt import _Primed  # noqa: PLC0415

    rest = stream_chunks(account, payload, settings, memory_block)
    try:
        first = await asyncio.wait_for(rest.__anext__(), timeout=settings.timeout_first_byte_s + 60)
    except StopAsyncIteration as exc:
        raise UpstreamError("server_error") from exc
    except TimeoutError as exc:
        raise UpstreamError("first_byte") from exc
    return _Primed(first, rest)


async def complete(account: Account, payload: dict[str, Any], settings: Settings, memory_block: str = "") -> Any:
    from aiswap.chatgpt import _obj  # noqa: PLC0415

    text: list[str] = []
    thinking: list[str] = []
    signature = ""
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
            if getattr(delta, "reasoning_content", None):
                thinking.append(delta.reasoning_content)
            if getattr(delta, "reasoning_signature", None):
                signature = delta.reasoning_signature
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
    if thinking:
        message["reasoning_content"] = "".join(thinking)
        message["reasoning_signature"] = signature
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


MEMORY_TOOLS = [
    {
        "name": "memory_save",
        "description": "Remember a durable fact for later conversations (rules, paths, decisions).",
        "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
    },
    {
        "name": "memory_search",
        "description": "Recall saved facts matching a query, best first.",
        "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
    },
    {
        "name": "memory_forget",
        "description": "Remove saved facts matching a query.",
        "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
    },
]


async def _last_id(db: Any, content: str, scope: str, subject: str) -> int:
    from sqlalchemy import text as sql_text  # noqa: PLC0415

    row = (
        await db.execute(
            sql_text(
                "SELECT id FROM memories WHERE content = :c AND scope = :s AND subject = :u ORDER BY id DESC LIMIT 1"
            ),
            {"c": content, "s": scope, "u": subject},
        )
    ).scalar()
    return int(row or 0)


async def _memory_tool(
    session_factory: Any, settings: Any, session: Session, name: str, arguments: dict[str, Any]
) -> str:
    from aiswap import memory as memory_mod  # noqa: PLC0415

    async with session_factory() as db:
        scope, subject = "agent", f"acct-{session.account_id}"
        if name == "memory_save":
            content = str(arguments.get("text") or "")
            await memory_mod.save(db, content, scope, subject, "tool")
            await db.commit()
            memory_id = await _last_id(db, content, scope, subject)
            await memory_mod.attach_embedding(session_factory, settings, memory_id, content)
            return "saved"
        if name == "memory_search":
            found = await memory_mod.search(
                db,
                str(arguments.get("query") or ""),
                scope,
                subject,
                session_factory=session_factory,
                settings=settings,
            )
            return "\n".join(f"- {item['content']}" for item in found) or "(nothing recalled)"
        if name == "memory_forget":
            removed = await memory_mod.forget(db, str(arguments.get("query") or ""), scope, subject)
            await db.commit()
            return f"removed {removed}"
    return f"unknown memory tool {name}"


async def handle_mcp(
    secret: str,
    message: dict[str, Any],
    session_factory: Any = None,
    settings: Any = None,
) -> dict[str, Any] | None:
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
        result = {"tools": [*session.tools, *(MEMORY_TOOLS if settings and settings.memory_enabled else [])]}
    elif method == "tools/call":
        params = message.get("params") or {}
        name = str(params.get("name", ""))
        try:
            if name.startswith("memory_") and settings and settings.memory_enabled and session_factory:
                text = await _memory_tool(session_factory, settings, session, name, params.get("arguments") or {})
            else:
                text = await mcp_call(secret, name, params.get("arguments") or {})
            result = {"content": [{"type": "text", "text": text}], "isError": False}
        except (ConnectionError, TimeoutError) as exc:
            result = {"content": [{"type": "text", "text": f"tool unavailable: {exc}"}], "isError": True}
    elif method == "ping":
        result = {}
    else:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": f"unknown method {method}"}}
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}
