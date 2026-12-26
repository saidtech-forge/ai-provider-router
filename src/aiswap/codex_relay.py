"""ChatGPT plan sessions: every request for a `codex` account, served by the owner's real `codex` CLI.

One `codex exec` process per turn (`--json` event stream on stdout):
- the first turn of a conversation is a fresh `codex exec`; every later turn resumes the same
  thread with `codex exec resume <thread_id>`, so the conversation continues in the CLI's own
  session store;
- the caller's tools are offered to the CLI as an MCP server hosted by this gateway at a
  one-time secret URL. When Codex calls one, the turn pauses inside the live process while the
  gateway waits for the caller's result (OpenCode, Cline, Claude Code…) and the answer resumes
  the same process — no replay, no new session;
- the CLI runs in its own `CODEX_HOME` (isolated from the owner's personal plugins and MCP
  servers, and one folder per account) with a read-only sandbox: it answers and calls tools,
  it never touches files;
- usage arrives in `turn.completed`; the gateway never reads or sends the plan's login.

Images ride along as files: `-i` for the first turn of a conversation.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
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

from aiswap import codex_cli
from aiswap.config import Settings
from aiswap.engine import UpstreamError
from aiswap.models import Account
from aiswap.proxy.streaming import GatewayError

SERVER = "aiswap"
IDLE_S = 240  # a turn waits this long for the caller's tool result (the exec process holds ~300-500 MB)
TOOL_TIMEOUT_SEC = IDLE_S
MAX_TURNS = "100"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
MAX_LINE_BYTES = 32 * 1024 * 1024
MAX_PROCESSES_PER_ACCOUNT = 3

SESSIONS: dict[str, Session] = {}  # by secret (live turns and threads waiting for the next turn)
BY_CALL_ID: dict[str, str] = {}  # tool call id -> session secret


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
    thread_id: str = ""
    process: asyncio.subprocess.Process | None = None
    events: asyncio.Queue[dict[str, Any] | None] = field(default_factory=asyncio.Queue)
    calls: list[PendingCall] = field(default_factory=list)  # Codex MCP calls not yet answered
    results: dict[str, str] = field(default_factory=dict)  # caller results waiting for the CLI's MCP call
    waiting: dict[str, asyncio.Future[str]] = field(default_factory=dict)  # MCP calls waiting for a result
    user_fps: list[str] = field(default_factory=list)  # fingerprints of the user messages already served
    turn_done: bool = False  # the running exec turn reached turn.completed/failed (resumable)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    last_used: float = field(default_factory=time.monotonic)
    dirs: list[str] = field(default_factory=list)
    finished: bool = False
    recent: list[str] = field(default_factory=list)  # last raw events, for the failure log
    stderr: str = ""

    def alive(self) -> bool:
        return not self.finished and self.process is not None and self.process.returncode is None

    def mid_turn(self) -> bool:
        """The exec process is running: a turn is streaming or waiting for the caller's tool results."""
        return self.alive()


# ---- request reading (same fingerprints as the Claude relay) ------------------------------------


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    return ""


def _images(content: Any) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    for part in content if isinstance(content, list) else []:
        if not isinstance(part, dict) or part.get("type") != "image_url":
            continue
        image = part.get("image_url")
        url = str(image.get("url") if isinstance(image, dict) else image or "")
        match = re.match(r"data:([a-z0-9.+-]+/[a-z0-9.+-]+);base64,", url, re.IGNORECASE)
        if match:
            blocks.append({"type": "image", "media_type": match.group(1), "data": url[match.end() :]})
        elif url.startswith(("http://", "https://")):
            blocks.append({"type": "image", "media_type": "image/url", "url": url})
    return blocks


def _fingerprint(message: dict[str, Any]) -> str:
    import hashlib  # noqa: PLC0415

    digest = hashlib.sha256(_text(message.get("content")).encode("utf-8"))
    for image in _images(message.get("content")):
        digest.update(json.dumps(image, sort_keys=True).encode())
    return digest.hexdigest()[:16]


def _user_fps(payload: dict[str, Any]) -> list[str]:
    return [_fingerprint(m) for m in payload.get("messages", []) if m.get("role") == "user"]


def _system(payload: dict[str, Any]) -> str:
    parts = [_text(m.get("content")) for m in payload.get("messages", []) if m.get("role") in {"system", "developer"}]
    return "\n\n".join(p for p in parts if p) or "You are a helpful assistant."


def mcp_tools(payload: dict[str, Any]) -> list[dict[str, Any]]:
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


def shape(payload: dict[str, Any]) -> tuple[Any, ...]:
    tools = json.dumps(mcp_tools(payload), sort_keys=True)
    return (
        str(payload.get("model") or ""),
        codex_cli.effort(payload),
        hashlib_sha256(tools),
        hashlib_sha256(_system(payload)),
    )


def hashlib_sha256(value: str) -> str:
    import hashlib  # noqa: PLC0415

    return hashlib.sha256(value.encode()).hexdigest()[:16]


_WORKDIR_RE = re.compile(r"(?im)^[-* ]*(?:primary |current )?working +directory[^:\n]*:")


def _workdir_note(system: str) -> str:
    """The CLI runs in an empty temp folder; point it at the caller's project folder."""
    match = _WORKDIR_RE.search(system)
    if not match:
        return ""
    folder = (system[match.end() :].splitlines() or [""])[0].strip("`'\" ")
    if not folder:
        return ""
    return (
        f"[Environment note: the user's project folder is {folder}. Every path in your tool calls refers to "
        "that folder on the user's machine. Ignore any other working directory you may have been told about.]\n\n"
    )


def _first_prompt(payload: dict[str, Any]) -> str:
    """The first turn's prompt: the conversation written out, tools results included."""
    lines: list[str] = []
    for message in payload.get("messages", []):
        role, text = message.get("role"), _text(message.get("content"))
        if role in {"system", "developer"} or not text:
            continue
        if role == "user":
            lines.append(f"[user]\n{text}")
        elif role == "assistant":
            lines.append(f"[assistant]\n{text}")
            for call in message.get("tool_calls") or []:
                function = call.get("function", {})
                lines.append(f"[assistant called tool {function.get('name')} with {function.get('arguments', '{}')}]")
        elif role == "tool":
            lines.append(f"[tool result]\n{text}")
    if not lines:
        raise UpstreamError("error:EmptyPrompt")
    note = _workdir_note(_system(payload))
    if len(lines) == 1 and lines[0].startswith("[user]\n"):
        return note + lines[0][len("[user]\n"):]
    return note + (
        "Conversation so far, including tools you already called and their results:\n\n"
        + "\n\n".join(lines)
        + "\n\nContinue as the assistant from here, calling tools when needed."
    )


def _next_prompt(payload: dict[str, Any]) -> str:
    """The next user message, plus any tool results and user text riding with them."""
    messages = payload.get("messages", [])
    parts: list[str] = []
    for message in messages:
        if message.get("role") == "tool":
            parts.append(f"[tool result]\n{_text(message.get('content')) or '(no output)'}")
    last = messages[-1] if messages else None
    text = _text(last.get("content")) if isinstance(last, dict) else ""
    if text:
        parts.append(text)
    return "\n\n".join(parts) or "continue"


# ---- session bookkeeping --------------------------------------------------------------------------


def _close(session: Session) -> None:
    session.finished = True
    if session.process is not None and session.process.returncode is None:
        if session.process.stdin is not None:
            with contextlib.suppress(Exception):
                session.process.stdin.close()
        with contextlib.suppress(ProcessLookupError):
            session.process.kill()
    transport = getattr(session.process, "_transport", None)
    if transport is not None:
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
        if not session.lock.locked() and now - session.last_used > IDLE_S:
            _close(session)  # an idle conversation (mid-turn waits keep the lock held) is forgotten


def _make_room(account_id: int) -> None:
    mine = [s for s in SESSIONS.values() if s.account_id == account_id]
    idle = sorted((s for s in mine if not s.lock.locked()), key=lambda s: (s.alive(), s.last_used))
    for session in idle[: max(0, len(mine) - MAX_PROCESSES_PER_ACCOUNT + 1)]:
        _close(session)


def _session_for_tool_results(payload: dict[str, Any], account: Account) -> Session | None:
    for message in payload.get("messages", []):
        if message.get("role") != "tool":
            continue
        session = SESSIONS.get(BY_CALL_ID.get(str(message.get("tool_call_id", ""))) or "")
        if session and session.mid_turn() and session.account_id == account.id:
            return session
    return None


def _session_for_next_turn(payload: dict[str, Any], account: Account) -> Session | None:
    fps, wanted = _user_fps(payload), shape(payload)
    for session in SESSIONS.values():
        if (
            session.turn_done  # its last exec turn is over; the thread can resume
            and not session.lock.locked()
            and session.thread_id
            and session.shape == wanted
            and session.account_id == account.id
            and session.user_fps == fps[:-1]
        ):
            return session
    return None


def deliver_results(session: Session, payload: dict[str, Any]) -> None:
    """Hand the caller's tool results to the waiting MCP calls."""
    pending = {c.call_id for c in session.calls}
    for message in payload.get("messages", []):
        if message.get("role") != "tool":
            continue
        call_id = str(message.get("tool_call_id", ""))
        if call_id not in pending:
            continue
        text = _text(message.get("content")) or "(no output)"
        future = session.waiting.pop(call_id, None)
        if future is not None and not future.done():
            future.set_result(text)
            session.calls = [c for c in session.calls if c.call_id != call_id]
            BY_CALL_ID.pop(call_id, None)
        else:
            session.results[call_id] = text  # the MCP call is still matching; it fetches this later


async def mcp_call(secret: str, name: str, arguments: dict[str, Any]) -> str:
    """Codex asks for a tool result: match it to its MCP call and return the caller's answer."""
    session = SESSIONS.get(secret)
    if session is None or session.finished:
        raise ConnectionError("unknown relay session")
    canon = (
        json.dumps(arguments, sort_keys=True, separators=(",", ":"))
        if not isinstance(arguments, str)
        else str(arguments)
    )
    canon = canon.strip()
    while not session.finished:
        free = [c for c in session.calls if c.name == name and c.call_id not in session.waiting]
        match = next((c for c in free if (c.arguments == canon or c.arguments == str(arguments))), None)
        if match is None and free:
            match = free[0]
        if match is not None:
            break
        if not session.alive():
            raise ConnectionError(f"no pending call for tool {name}")
        await asyncio.sleep(0.05)
    else:
        raise ConnectionError("relay session closed")
    if match.call_id in session.results:
        text = session.results.pop(match.call_id)
        return text
    future: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    session.waiting[match.call_id] = future
    return await asyncio.wait_for(future, timeout=IDLE_S)


# ---- processes -------------------------------------------------------------------------------------


async def _read(session: Session) -> None:
    assert session.process is not None and session.process.stdout is not None  # noqa: S101
    try:
        while True:
            line = await session.process.stdout.readline()
            if not line:
                break
            text = line.decode("utf-8", "replace")
            session.recent = [*session.recent[-39:], text[:400] + "\n"]
            with contextlib.suppress(json.JSONDecodeError):
                await session.events.put(json.loads(text))
    finally:
        if session.process.stderr is not None:
            with contextlib.suppress(Exception):
                session.stderr = (await asyncio.wait_for(session.process.stderr.read(), timeout=5)).decode(
                    "utf-8", "replace"
                )[-2000:]
        await session.events.put(None)


def _log_failure(session: Session, reason: str) -> None:
    from platformdirs import user_data_dir  # noqa: PLC0415

    path = Path(user_data_dir("aiswap", appauthor=False)) / "codex-relay-last-error.log"
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            f"{time.strftime('%Y-%m-%d %H:%M:%S')} reason={reason}\n--- stderr\n{session.stderr}\n--- last events\n"
            + "".join(session.recent),
            encoding="utf-8",
        )


_IMAGE_SUFFIXES = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif"}


async def _images_files(session_dirs: list[str], payload: dict[str, Any]) -> list[str]:
    """Base64 image parts become files the CLI can attach; URLs are skipped (the CLI cannot fetch)."""
    paths: list[str] = []
    for message in payload.get("messages", []):
        if message.get("role") != "user":
            continue
        for image in _images(message.get("content")):
            if image.get("url"):
                continue
            media, data = image.get("media_type") or "image/png", image.get("data") or ""
            import base64  # noqa: PLC0415

            try:
                raw = base64.b64decode(data)
            except (ValueError, TypeError):
                continue
            suffix = _IMAGE_SUFFIXES.get(media, ".png")
            handle = tempfile.NamedTemporaryFile(  # noqa: SIM115 - the CLI reads it, then the dir is removed
                prefix="aiswap-img-", suffix=suffix, dir=session_dirs[0] if session_dirs else None, delete=False
            )
            handle.write(raw)
            handle.close()
            paths.append(handle.name)
    return paths


async def _spawn(
    account: Account,
    payload: dict[str, Any],
    settings: Settings,
    prompt: str,
    resume: Session | None,
    memory_block: str = "",
) -> Session:
    session = Session(
        secret=pysecrets.token_urlsafe(32),
        account_id=account.id,
        shape=shape(payload),
        tools=mcp_tools(payload),
    )
    workdir = tempfile.mkdtemp(prefix="aiswap-codex-")
    session.dirs = [workdir]
    try:
        command = codex_cli.cli_command()
    except OSError as exc:
        raise UpstreamError("error:CodexCliMissing") from exc
    args = [
        *command,
        "exec",
        "--json",
        "--skip-git-repo-check",
        "-s",
        "read-only",
        "-C",
        workdir,
        "-c",
        'approval_policy="never"',
        "-c",
        f"mcp_servers.{SERVER}.url=\"http://127.0.0.1:{settings.port}/mcp/codex/{session.secret}\"",
        "-c",
        f"mcp_servers.{SERVER}.tool_timeout_sec={TOOL_TIMEOUT_SEC}",
    ]
    model = str(payload.get("model") or "")
    if model.startswith("gpt-"):
        args += ["-m", model]
    level = codex_cli.effort(payload)
    if level:
        args += ["-c", f'model_reasoning_effort="{level}"']
    for image in await _images_files(session.dirs, payload):
        args += ["-i", image]
    if resume is not None:
        args += ["resume", resume.thread_id]
    env = codex_cli.cli_env(account)
    _make_room(account.id)
    SESSIONS[session.secret] = session
    if resume is not None:  # the thread continues under a new process under the same session
        _close_process(resume)
        for future in resume.waiting.values():
            if not future.done():
                future.set_exception(ConnectionError("relay session resumed without the tool results"))
        for call_id in [c for c, s in BY_CALL_ID.items() if s == resume.secret]:
            BY_CALL_ID.pop(call_id, None)
        session.thread_id = resume.thread_id
        session.user_fps = resume.user_fps
        session.dirs = [*session.dirs, *resume.dirs]
        resume.finished = True
        SESSIONS.pop(resume.secret, None)
        resume.process = None
    try:
        session.process = await asyncio.create_subprocess_exec(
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
        raise UpstreamError("error:CodexCliMissing") from exc
    if session.process.stdin is not None:
        prompt_text = f"{memory_block}\n\n{prompt}" if memory_block else prompt
        session.process.stdin.write(prompt_text.encode("utf-8"))
        with contextlib.suppress(Exception):
            await session.process.stdin.drain()
        session.process.stdin.close()
    asyncio.get_running_loop().create_task(_read(session))
    return session


def _close_process(session: Session) -> None:
    if session.process is not None and session.process.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            session.process.kill()
    transport = getattr(session.process, "_transport", None)
    if transport is not None:
        with contextlib.suppress(Exception):
            transport.close()
    session.process = None


def _take_resumable(payload: dict[str, Any], account: Account) -> Session | None:
    """A session whose last turn is over and whose user messages match this request's prefix."""
    return _session_for_next_turn(payload, account)


# ---- turns -----------------------------------------------------------------------------------------


async def _turn(session: Session, settings: Settings) -> AsyncIterator[Any]:
    """Stream one exec turn: agent message text, tool calls (the turn pauses), then usage and stop."""
    while True:
        try:
            event = await asyncio.wait_for(session.events.get(), timeout=settings.timeout_idle_s + 60)
        except TimeoutError as exc:
            _log_failure(session, "no events (stall)")
            _close(session)
            raise UpstreamError("timeout") from exc
        if event is None:
            _log_failure(session, "cli exited without a result")
            code = session.process.returncode if session.process is not None else None
            _close_process(session)
            if code not in (None, 0):
                raise codex_cli.classify(session.stderr or f"exit {code}")
            _close(session)
            raise UpstreamError("server_error")
        session.last_used = time.monotonic()
        kind = event.get("type")
        if kind == "thread.started" and not session.thread_id:
            session.thread_id = str(event.get("thread_id") or "")
        elif kind == "error":
            _log_failure(session, str(event.get("message") or ""))
            _close_process(session)
            _close(session)
            raise codex_cli.classify(str(event.get("message") or "codex error"))
        elif kind == "item.completed":
            item = event.get("item") or {}
            item_type = item.get("type")
            if item_type == "agent_message" and item.get("text"):
                yield codex_cli._chunk({"content": str(item["text"])})
            elif item_type == "reasoning" and (item.get("text") or item.get("summary")):
                raw = item.get("text") or item.get("summary")
                if isinstance(raw, str):
                    text = raw
                elif isinstance(raw, list):
                    text = " ".join(str(p.get("text") or "") for p in raw if isinstance(p, dict))
                else:
                    text = ""
                if text:
                    yield codex_cli._chunk({"reasoning_content": text})
            elif item_type == "mcp_tool_call":
                server = str(item.get("server") or "")
                if server != SERVER or str(item.get("status") or "") == "failed":
                    continue
                name = str(item.get("tool") or "")
                name = name.removeprefix(f"{SERVER}__")  # codex qualifies MCP tools as <server>__<tool>
                if name.startswith("memory_"):
                    continue  # gateway-side memory resolves itself; the turn keeps streaming
                arguments = item.get("arguments")
                raw_arguments = (
                    arguments if isinstance(arguments, str) else json.dumps(arguments, separators=(",", ":"))
                )
                call_id = f"call_{uuid.uuid4().hex[:24]}"
                session.calls.append(PendingCall(call_id=call_id, name=name, arguments=raw_arguments))
                BY_CALL_ID[call_id] = session.secret
                out = {
                    "index": 0,
                    "id": call_id,
                    "type": "function",
                    "function": {"name": name, "arguments": raw_arguments},
                }
                yield codex_cli._chunk({"tool_calls": [out]})
                yield codex_cli._chunk({}, "tool_calls")
                return  # the process stays alive waiting for the caller's result
        elif kind == "turn.completed":
            session.turn_done = True
            usage = event.get("usage") or {}
            yield codex_cli._chunk({}, "stop")
            yield codex_cli._chunk(usage_data=codex_cli.usage(usage if isinstance(usage, dict) else {}))
            return
        elif kind == "turn.failed":
            session.turn_done = True
            _log_failure(session, str(event.get("error") or ""))
            _close_process(session)
            _close(session)
            raise codex_cli.classify(str(event.get("error") or "turn failed"))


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
    messages = payload.get("messages", [])
    last = messages[-1] if messages else None
    resumable = _take_resumable(payload, account)
    if resumable is not None and isinstance(last, dict) and last.get("role") == "user" and _text(last.get("content")):
        prompt = _next_prompt(payload)
        session = await _spawn(account, payload, settings, prompt, resumable, memory_block)
    else:
        prompt = _first_prompt(payload)
        session = await _spawn(account, payload, settings, prompt, None, memory_block)
    async with session.lock:
        session.user_fps = fps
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
    except GatewayError:
        raise
    return _Primed(first, rest)


async def complete(account: Account, payload: dict[str, Any], settings: Settings, memory_block: str = "") -> Any:
    from aiswap.chatgpt import _obj  # noqa: PLC0415

    text: list[str] = []
    thinking: list[str] = []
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


# ---- MCP endpoint (JSON-RPC over HTTP, the CLI is the only client) --------------------------------


async def handle_mcp(secret: str, message: dict[str, Any]) -> dict[str, Any] | None:
    method = message.get("method")
    msg_id = message.get("id")
    session = SESSIONS.get(secret)
    if msg_id is None:
        return None
    if session is None or session.finished:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32001, "message": "unknown relay session"}}
    session.last_used = time.monotonic()
    if method == "initialize":
        version = (message.get("params") or {}).get("protocolVersion") or "2025-06-18"
        result: dict[str, Any] = {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "aiswap-codex", "version": "1"},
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
