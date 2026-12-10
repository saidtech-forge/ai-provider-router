"""ChatGPT plan usage through the Codex sign-in OpenAI lets third-party tools use.

Codex OAuth (device code against auth.openai.com, public client id), one rotating refresh token per
account, and inference through `POST https://chatgpt.com/backend-api/codex/responses` with the
account id the OAuth token names, `store: false` and `stream: true`. Credentials live in the OS
credential store; refreshes are serialised per account and the replacement refresh token is
persisted first, because the old one dies on use.
"""

from __future__ import annotations

import asyncio
import base64
import json
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import httpx

from aiswap import secrets
from aiswap.config import Settings
from aiswap.engine import UpstreamError
from aiswap.models import Account

ISSUER = "https://auth.openai.com"
DEVICE_CODE_URL = f"{ISSUER}/api/accounts/deviceauth/usercode"
DEVICE_POLL_URL = f"{ISSUER}/api/accounts/deviceauth/token"
TOKEN_URL = f"{ISSUER}/oauth/token"
REVOKE_URL = f"{ISSUER}/oauth/revoke"
DEVICE_REDIRECT = f"{ISSUER}/deviceauth/callback"
DEVICE_URL = f"{ISSUER}/codex/device"  # where the owner types the code
CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"  # the public Codex client
API_BASE = "https://chatgpt.com/backend-api/codex"
MODELS_URL = f"{API_BASE}/models"
# What the plan serves when the backend will not list models; refreshed rows replace these.
FALLBACK_MODELS = ["gpt-6-luna", "gpt-6-luna-900k", "gpt-5.6-luna", "gpt-5.6-luna-900k"]
REFRESH_MARGIN_S = 300
ATTEMPT_TTL_S = 15 * 60
SECRET_FIELDS = ["oauth_access", "oauth_refresh", "oauth_expiry", "oauth_id", "oauth_meta"]

TERMINAL_REFRESH_ERRORS = {
    "invalid_grant",
    "invalid_refresh_token",
    "token_expired",
    "refresh_token_expired",
    "refresh_token_invalidated",
    "refresh_token_reused",
}
QUOTA_CODES = {"subscription_sharing_usage_limit_exceeded", "subscription_sharing_user_not_eligible"}
AUTH_CODES = {"subscription_sharing_invalid_user"}
UNAVAILABLE_CODES = {"subscription_sharing_usage_unavailable", "subscription_sharing_user_unavailable"}


class LoginRequired(Exception):
    """The stored session can no longer be renewed; the owner must sign in again."""


class LoginError(Exception):
    """A sign-in attempt failed; the message is safe to show the owner."""


@dataclass
class Attempt:
    id: str
    device_auth_id: str
    user_code: str
    interval: int
    account_id: int | None = None
    status: str = "pending"  # pending | done | error
    detail: str = ""
    label: str = ""
    next_poll: float = 0.0
    creds: Any = None  # set once OpenAI approves; the caller stores the account
    created: float = field(default_factory=time.monotonic)


ATTEMPTS: dict[str, Attempt] = {}

def _prune() -> None:
    now = time.monotonic()
    for key in [k for k, a in ATTEMPTS.items() if now - a.created > ATTEMPT_TTL_S]:
        del ATTEMPTS[key]


async def _device_request() -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post(
            DEVICE_CODE_URL, json={"client_id": CLIENT_ID}, headers={"Content-Type": "application/json"}
        )
    if response.status_code == 429:
        raise LoginError("OpenAI is limiting sign-in requests from this network; try again in a minute")
    if response.status_code != 200:
        raise LoginError(f"OpenAI refused to start the sign-in (HTTP {response.status_code}: {_error_text(response)})")
    data = response.json()
    if not data.get("user_code") or not data.get("device_auth_id"):
        raise LoginError("OpenAI returned an incomplete sign-in code")
    return data


async def start_attempt(reauth: dict[str, Any] | None = None) -> tuple[Attempt, str]:
    """Begin a sign-in: OpenAI shows a code, the owner enters it at DEVICE_URL, we poll."""
    _prune()
    data = await _device_request()
    attempt = Attempt(
        id=uuid.uuid4().hex,
        device_auth_id=str(data["device_auth_id"]),
        user_code=str(data["user_code"]),
        interval=max(3, int(data.get("interval") or 5)),
        account_id=(reauth or {}).get("account_id"),
    )
    ATTEMPTS[attempt.id] = attempt
    return attempt, DEVICE_URL

def new_host_id() -> str:
    return f"urn:uuid:{uuid.uuid4()}"


async def _token_request(data: dict[str, str]) -> httpx.Response:
    async with httpx.AsyncClient(timeout=20) as client:
        return await client.post(TOKEN_URL, data=data, headers={"Accept": "application/json"})


@dataclass
class Credentials:
    access_token: str
    refresh_token: str
    id_token: str
    expires_at: float
    meta: dict[str, Any]


def _claims(token: str) -> dict[str, Any]:
    """What the OAuth token says about the account; never raises on a malformed token."""
    try:
        parts = token.split(".")
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload))
    except (IndexError, ValueError, TypeError):
        return {}
    auth = data.get("https://api.openai.com/auth")
    return {**data, **({"auth": auth} if isinstance(auth, dict) else {})}


def account_headers(access_token: str) -> dict[str, str]:
    """Identity plus the workspace the token names, which the Codex backend requires."""
    claims = _claims(access_token)
    auth = claims.get("auth") or {}
    headers = {"User-Agent": "aiswap", "originator": "aiswap"}
    if isinstance(auth.get("chatgpt_account_id"), str):
        headers["ChatGPT-Account-ID"] = auth["chatgpt_account_id"]
    residency = auth.get("chatgpt_data_residency") or auth.get("chatgpt_compute_residency")
    if isinstance(residency, str) and residency.strip():
        headers["x-openai-internal-codex-residency"] = residency.strip()
    return headers


def _credentials(tokens: dict[str, Any]) -> Credentials:
    access = str(tokens.get("access_token", ""))
    refresh = str(tokens.get("refresh_token", ""))
    if not access or not refresh:
        raise LoginError("OpenAI returned no usable token; sign in again")
    claims = _claims(access)
    auth = claims.get("auth") or {}
    return Credentials(
        access_token=access,
        refresh_token=refresh,
        id_token=str(tokens.get("id_token", "")),
        expires_at=time.time() + int(tokens.get("expires_in", 3600)),
        meta={
            "subject": str(claims.get("sub") or auth.get("chatgpt_account_id") or ""),
            "email": str(claims.get("email") or ""),
            "account_id": auth.get("chatgpt_account_id") or "",
            "plan": str(auth.get("chatgpt_plan_type") or ""),
        },
    )


async def _exchange(code_resp: dict[str, Any]) -> Credentials:
    """Swap the approved device sign-in for tokens."""
    code = str(code_resp.get("authorization_code", ""))
    verifier = str(code_resp.get("code_verifier", ""))
    if not code or not verifier:
        raise LoginError("OpenAI approved the sign-in but returned no code")
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post(
            TOKEN_URL,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": DEVICE_REDIRECT,
                "client_id": CLIENT_ID,
                "code_verifier": verifier,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
        )
    if response.status_code != 200:
        raise LoginError(f"OpenAI rejected the sign-in code (HTTP {response.status_code}: {_error_text(response)})")
    return _credentials(response.json())


async def poll_attempt(attempt: Attempt) -> None:
    """Ask OpenAI whether the owner finished; exchange once, and keep the outcome on the attempt."""
    if attempt.status != "pending":
        return
    now = time.monotonic()
    if now < attempt.next_poll or now - attempt.created > ATTEMPT_TTL_S:
        if now - attempt.created > ATTEMPT_TTL_S:
            attempt.status, attempt.detail = "error", "The sign-in timed out; start it again."
        return
    attempt.next_poll = now + attempt.interval
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            response = await client.post(
                DEVICE_POLL_URL,
                json={"device_auth_id": attempt.device_auth_id, "user_code": attempt.user_code},
                headers={"Content-Type": "application/json"},
            )
    except httpx.HTTPError:
        return  # a blip is not an answer; the next poll asks again
    if response.status_code in {403, 404}:
        return  # the owner has not finished in the browser yet
    if response.status_code != 200:
        attempt.status, attempt.detail = "error", f"OpenAI answered HTTP {response.status_code}"
        return
    try:
        attempt.creds = await _exchange(response.json())
    except (LoginError, httpx.HTTPError) as exc:
        attempt.status, attempt.detail = "error", str(exc)

def save_credentials(account_id: int, creds: Credentials) -> str:
    """Persist every field; the refresh token goes first because it is the one that cannot be lost."""
    secrets.set_secret(account_id, "oauth_refresh", creds.refresh_token)
    secrets.set_secret(account_id, "oauth_access", creds.access_token)
    secrets.set_secret(account_id, "oauth_expiry", str(creds.expires_at))
    secrets.set_secret(account_id, "oauth_id", creds.id_token)
    secrets.set_secret(account_id, "oauth_meta", json.dumps(creds.meta))
    return secrets.refs_for(account_id, SECRET_FIELDS)


def read_meta(account: Account) -> dict[str, Any]:
    ref = json.loads(account.secret_refs).get("oauth_meta")
    raw = secrets.get_secret(ref) if ref else None
    return json.loads(raw) if raw else {}


def reauth_info(account: Account) -> dict[str, Any]:
    return {"account_id": account.id}


def _two_step(access: str) -> None:
    """Hook for tests: lets a test swap the exchange step without a network call."""


_locks: dict[tuple[int, int], asyncio.Lock] = {}


async def access_token(account: Account) -> str:
    """A valid access token, refreshing under a per-account lock. Raises LoginRequired."""
    refs = json.loads(account.secret_refs)
    lock = _locks.setdefault((id(asyncio.get_running_loop()), account.id), asyncio.Lock())
    async with lock:
        access = secrets.get_secret(refs["oauth_access"]) if refs.get("oauth_access") else None
        expiry = float(secrets.get_secret(refs["oauth_expiry"]) or 0) if refs.get("oauth_expiry") else 0.0
        if access and expiry - time.time() > REFRESH_MARGIN_S:
            return access
        refresh = secrets.get_secret(refs["oauth_refresh"]) if refs.get("oauth_refresh") else None
        if not refresh:
            raise LoginRequired("no refresh token stored")
        try:
            response = await _token_request(
                {"grant_type": "refresh_token", "client_id": CLIENT_ID, "refresh_token": refresh}
            )
        except httpx.HTTPError as exc:
            raise UpstreamError("network") from exc
        if response.status_code == 200:
            tokens = response.json()
            secrets.set_secret(account.id, "oauth_refresh", str(tokens.get("refresh_token", refresh)))
            secrets.set_secret(account.id, "oauth_access", str(tokens["access_token"]))
            secrets.set_secret(account.id, "oauth_expiry", str(time.time() + int(tokens.get("expires_in", 3600))))
            if tokens.get("id_token"):
                secrets.set_secret(account.id, "oauth_id", str(tokens["id_token"]))
            return str(tokens["access_token"])
        code = _error_code(response)
        if response.status_code in {400, 401} and (code in TERMINAL_REFRESH_ERRORS or response.status_code == 401):
            raise LoginRequired(code or "refresh rejected")
        raise UpstreamError("server_error" if response.status_code >= 500 else "network")


def _error_text(response: httpx.Response) -> str:
    """OpenAI's error code and description for the owner; error bodies carry no credentials."""
    try:
        body = response.json()
    except ValueError:
        return response.text[:200]
    if not isinstance(body, dict):
        return str(body)[:200]
    error = body.get("error")
    if isinstance(error, dict):
        return f"{error.get('code') or error.get('type') or ''} {error.get('message') or ''}".strip()[:300]
    return f"{error or ''} {body.get('error_description') or body.get('message') or ''}".strip()[:300]


def _error_code(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return ""
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        return str(error.get("code") or error.get("type") or "")
    return str(error or "")


async def list_models(token: str) -> list[dict[str, Any]]:
    """What the plan serves: the backend's list when it answers, else the last known ids."""
    headers = {"Authorization": f"Bearer {token}", **account_headers(token)}
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            response = await client.get(MODELS_URL, headers=headers, params={"client_version": "aiswap"})
        if response.status_code == 200:
            items = response.json()
            rows = (items.get("models", items.get("data", [])) if isinstance(items, dict) else items) or []
            found = [{"id": row.get("id") or row.get("slug")} for row in rows if isinstance(row, dict)]
            if found:
                return found
    except (httpx.HTTPError, ValueError):
        pass
    return [{"id": model_id} for model_id in FALLBACK_MODELS]


async def revoke(account: Account) -> None:
    """Best effort: end the renewable session at OpenAI when the account is removed."""
    refs = json.loads(account.secret_refs)
    refresh = secrets.get_secret(refs["oauth_refresh"]) if refs.get("oauth_refresh") else None
    if not refresh:
        return
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            await client.post(
                REVOKE_URL,
                data={"token": refresh, "token_type_hint": "refresh_token", "client_id": CLIENT_ID},
            )
    except httpx.HTTPError:
        return


# ---- Responses API transport -------------------------------------------------------------


class _Obj(SimpleNamespace):
    def model_dump(self) -> Any:
        return _plain(self)


def _plain(value: Any) -> Any:
    if isinstance(value, SimpleNamespace):
        return {k: _plain(v) for k, v in vars(value).items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def _obj(value: Any) -> Any:
    if isinstance(value, dict):
        return _Obj(**{k: _obj(v) for k, v in value.items()})
    if isinstance(value, list):
        return [_obj(v) for v in value]
    return value


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
    return ""


def _input_parts(content: Any) -> Any:
    if isinstance(content, str) or content is None:
        return content or ""
    parts: list[dict[str, Any]] = []
    for part in content:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "text":
            parts.append({"type": "input_text", "text": part.get("text", "")})
        elif part.get("type") == "image_url":
            image = part.get("image_url")
            url = image.get("url") if isinstance(image, dict) else image
            if url:
                parts.append({"type": "input_image", "image_url": url})
    return parts


def build_request(payload: dict[str, Any]) -> dict[str, Any]:
    """Chat-completions payload → Responses request (system text becomes `instructions`)."""
    instructions: list[str] = []
    items: list[dict[str, Any]] = []
    for message in payload.get("messages", []):
        role = message.get("role")
        content = message.get("content")
        if role in {"system", "developer"}:
            if _text(content):
                instructions.append(_text(content))
        elif role == "user":
            items.append({"role": "user", "content": _input_parts(content)})
        elif role == "assistant":
            if _text(content):
                items.append({"role": "assistant", "content": [{"type": "output_text", "text": _text(content)}]})
            for call in message.get("tool_calls") or []:
                function = call.get("function", {})
                items.append(
                    {
                        "type": "function_call",
                        "call_id": call.get("id", ""),
                        "name": function.get("name", ""),
                        "arguments": function.get("arguments", "{}"),
                    }
                )
        elif role == "tool":
            items.append(
                {"type": "function_call_output", "call_id": message.get("tool_call_id", ""), "output": _text(content)}
            )
    body: dict[str, Any] = {"model": payload.get("model"), "input": items, "store": False, "stream": True}
    if instructions:
        body["instructions"] = "\n\n".join(instructions)
    tools = [
        {
            "type": "function",
            "name": tool["function"]["name"],
            "description": tool["function"].get("description", ""),
            "parameters": tool["function"].get("parameters") or {"type": "object", "properties": {}},
        }
        for tool in payload.get("tools") or []
        if isinstance(tool, dict) and tool.get("type") == "function" and tool.get("function")
    ]
    if tools:
        body["tools"] = tools
        choice = payload.get("tool_choice")
        if isinstance(choice, dict) and choice.get("function"):
            body["tool_choice"] = {"type": "function", "name": choice["function"]["name"]}
        elif choice in {"auto", "none", "required"}:
            body["tool_choice"] = choice
        if payload.get("parallel_tool_calls") is not None:
            body["parallel_tool_calls"] = payload["parallel_tool_calls"]
    return body


def _http_error(status: int, response: httpx.Response, body: bytes) -> UpstreamError:
    headers = {k: v for k, v in response.headers.items()}
    code = ""
    try:
        parsed = json.loads(body)
        error = parsed.get("error") if isinstance(parsed, dict) else None
        code = str(error.get("code", "")) if isinstance(error, dict) else ""
    except ValueError:
        pass
    if code in QUOTA_CODES:
        return UpstreamError("quota", headers)
    if status == 401 or code in AUTH_CODES:
        return UpstreamError("auth", headers)
    if status == 429:
        return UpstreamError("rate_limit", headers)
    if status >= 500 or code in UNAVAILABLE_CODES:
        return UpstreamError("server_error", headers)
    if status == 403:
        return UpstreamError("auth", headers)
    return UpstreamError(f"error:{code or 'BadRequest'}", headers)


def _failure(event: dict[str, Any]) -> UpstreamError:
    error = (event.get("response") or {}).get("error") or event.get("error") or {}
    code = str(error.get("code", "")) if isinstance(error, dict) else ""
    if code in QUOTA_CODES:
        return UpstreamError("quota")
    if code in AUTH_CODES:
        return UpstreamError("auth")
    if code in UNAVAILABLE_CODES:
        return UpstreamError("server_error")
    return UpstreamError(f"error:{code or 'ResponseFailed'}")


def _usage(raw: dict[str, Any]) -> dict[str, Any]:
    cached = (raw.get("input_tokens_details") or {}).get("cached_tokens", 0)
    prompt, completion = int(raw.get("input_tokens", 0)), int(raw.get("output_tokens", 0))
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": int(raw.get("total_tokens", prompt + completion)),
        "prompt_tokens_details": {"cached_tokens": int(cached or 0)},
    }


def _chunk(delta: dict[str, Any] | None = None, finish: str | None = None, usage: dict[str, Any] | None = None) -> Any:
    choices = [{"index": 0, "delta": delta or {}, "finish_reason": finish}] if (delta is not None or finish) else []
    return _obj({"choices": choices, "usage": usage})


async def stream_chunks(token: str, payload: dict[str, Any], settings: Settings) -> AsyncIterator[Any]:
    """Responses SSE events as chat-completion chunks. Failures raise UpstreamError."""
    timeout = httpx.Timeout(settings.timeout_connect_s, read=settings.timeout_idle_s, write=30, pool=30)
    headers = {"Authorization": f"Bearer {token}", "Accept": "text/event-stream", **account_headers(token)}
    tool_index: dict[str, int] = {}
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:  # noqa: SIM117 — nested on purpose
            async with client.stream(
                "POST", f"{API_BASE}/responses", json=build_request(payload), headers=headers
            ) as resp:
                if resp.status_code != 200:
                    raise _http_error(resp.status_code, resp, await resp.aread())
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    raw = line[5:].strip()
                    if not raw or raw == "[DONE]":
                        continue
                    event = json.loads(raw)
                    kind = event.get("type", "")
                    if kind == "response.output_text.delta":
                        yield _chunk({"content": event.get("delta", "")})
                    elif (
                        kind == "response.output_item.added"
                        and (event.get("item") or {}).get("type") == "function_call"
                    ):
                        item = event["item"]
                        number = len(tool_index)
                        tool_index[str(item.get("id", number))] = number
                        call = {
                            "index": number,
                            "id": item.get("call_id", ""),
                            "type": "function",
                            "function": {"name": item.get("name", ""), "arguments": ""},
                        }
                        yield _chunk({"tool_calls": [call]})
                    elif kind == "response.function_call_arguments.delta":
                        number = tool_index.get(str(event.get("item_id")), max(len(tool_index) - 1, 0))
                        yield _chunk(
                            {"tool_calls": [{"index": number, "function": {"arguments": event.get("delta", "")}}]}
                        )
                    elif kind == "response.completed":
                        response = event.get("response") or {}
                        yield _chunk({}, "tool_calls" if tool_index else "stop")
                        yield _chunk(usage=_usage(response.get("usage") or {}))
                        return
                    elif kind in {"response.failed", "response.incomplete", "error"}:
                        raise _failure(event)
        raise UpstreamError("server_error")  # the stream ended without response.completed
    except httpx.TimeoutException as exc:
        raise UpstreamError("timeout") from exc
    except httpx.HTTPError as exc:
        raise UpstreamError("network") from exc


class _Primed:
    """An async iterator that replays an already-read first chunk."""

    def __init__(self, first: Any, rest: AsyncIterator[Any]) -> None:
        self._first, self._rest, self._used = first, rest, False

    def __aiter__(self) -> _Primed:
        return self

    async def __anext__(self) -> Any:
        if not self._used:
            self._used = True
            return self._first
        return await self._rest.__anext__()


async def open_stream(token: str, payload: dict[str, Any], settings: Settings) -> _Primed:
    """Open the stream and read its first chunk so a failure still triggers failover."""
    rest = stream_chunks(token, payload, settings)
    try:
        first = await asyncio.wait_for(rest.__anext__(), timeout=settings.timeout_first_byte_s)
    except StopAsyncIteration as exc:
        raise UpstreamError("server_error") from exc
    except TimeoutError as exc:
        raise UpstreamError("first_byte") from exc
    return _Primed(first, rest)


async def complete(token: str, payload: dict[str, Any], settings: Settings) -> Any:
    """Non-streaming call: consume the stream into one chat-completion response object."""
    text: list[str] = []
    calls: dict[int, dict[str, Any]] = {}
    finish = "stop"
    usage: dict[str, Any] | None = None
    async for chunk in stream_chunks(token, payload, settings):
        if chunk.usage is not None:
            usage = chunk.usage.model_dump() if hasattr(chunk.usage, "model_dump") else chunk.usage
        for choice in chunk.choices:
            delta = choice.delta
            if getattr(delta, "content", None):
                text.append(delta.content)
            for call in getattr(delta, "tool_calls", None) or []:
                slot = calls.setdefault(
                    call.index, {"id": "", "type": "function", "function": {"name": "", "arguments": ""}}
                )
                if getattr(call, "id", None):
                    slot["id"] = call.id
                function = getattr(call, "function", None)
                if function is not None and getattr(function, "name", None):
                    slot["function"]["name"] = function.name
                if function is not None and getattr(function, "arguments", None):
                    slot["function"]["arguments"] += function.arguments
            if choice.finish_reason:
                finish = choice.finish_reason
    message: dict[str, Any] = {"role": "assistant", "content": "".join(text) or None}
    if calls:
        message["tool_calls"] = [calls[i] for i in sorted(calls)]
    data = {
        "id": f"chatcmpl-{uuid.uuid4().hex}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": payload.get("model"),
        "choices": [{"index": 0, "message": message, "finish_reason": finish}],
        "usage": usage,
    }
    return _obj(data)


# ---- completing a sign-in ----------------------------------------------------------------


async def host_id(session: Any) -> str:
    """One stable id per installation, reused for every sign-in on this machine."""
    from aiswap.models import Setting  # noqa: PLC0415

    row = await session.get(Setting, "ext_agent_host_id")
    if row is not None:
        return str(json.loads(row.value))
    value = new_host_id()
    session.add(Setting(key="ext_agent_host_id", value=json.dumps(value)))
    await session.flush()
    return value


async def complete_login(session_factory: Any, attempt: Attempt, creds: Credentials) -> None:
    """Store an approved sign-in: create the account, or renew the one it belongs to."""
    from sqlalchemy import select  # noqa: PLC0415

    from aiswap import catalog  # noqa: PLC0415
    from aiswap import router as pool_router  # noqa: PLC0415
    from aiswap.notifier import notify  # noqa: PLC0415

    async with session_factory() as session:
        if attempt.account_id is not None:
            account = await session.get(Account, attempt.account_id)
            if account is None:
                raise LoginError("the account was removed during sign-in")
            if read_meta(account).get("subject") != creds.meta["subject"]:
                raise LoginError("this is a different ChatGPT account than the one being renewed")
            account.secret_refs = save_credentials(account.id, creds)
            account.state = "active"
            account.disabled_reason = None
            await pool_router.clear_pool_state(session, account.id)
        else:
            base = f"chatgpt-{(creds.meta.get('email') or 'account').split('@')[0]}"
            taken = set((await session.execute(select(Account.label))).scalars().all())
            label, number = base, 2
            while label in taken:
                label, number = f"{base}-{number}", number + 1
            account = Account(provider="chatgpt", label=label, kind="oauth_subscription", state="active", tos_ack=True)
            session.add(account)
            await session.flush()
            account.secret_refs = save_credentials(account.id, creds)
        await notify(
            session, "system", f"{account.label}: ChatGPT connected", "Requests can now use your ChatGPT plan."
        )
        await session.commit()
        try:
            await catalog.refresh_account(session, account)
            await session.commit()
        except Exception:  # noqa: BLE001 - the account is usable; the daily refresh will list its models
            await session.rollback()
        attempt.label = account.label
    attempt.status = "done"
