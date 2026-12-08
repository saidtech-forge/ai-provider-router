"""App state, guards and per-request context shared by routes and the app factory."""

from __future__ import annotations

import hashlib
import secrets as pysecrets
from pathlib import Path
from typing import Any

from fastapi import Request

from aiswap.answers import AnswerCache
from aiswap.config import Settings
from aiswap.proxy.errors import ProtocolErrors
from aiswap.proxy.streaming import ChainRunner, RequestMeta

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]"}


class AppState:
    def __init__(
        self,
        session_factory: Any,
        settings: Settings,
        static_dir: Path | None,
        spa_token_fn: Any = None,
    ) -> None:
        self.session_factory = session_factory
        self.settings = settings
        self.static_dir = static_dir
        self.jobs: list[Any] = []
        self.reuse = AnswerCache()
        self._spa_token_fn = spa_token_fn

    def spa_token(self) -> str | None:
        """Plaintext proxy token for dashboard auto-auth (loopback-served pages only)."""
        if self._spa_token_fn is not None:
            return self._spa_token_fn()
        try:
            from aiswap import secrets  # noqa: PLC0415

            return secrets.get_proxy_token()
        except Exception:  # noqa: BLE001 — dashboard must render even if keyring hiccups
            return None


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def generate_token() -> str:
    return pysecrets.token_urlsafe(32)


class GatewayAuthError(Exception):
    def __init__(self, status: int) -> None:
        self.status = status
        super().__init__(f"auth failure {status}")


async def guard(request: Request) -> None:
    """Host + token guard as a router dependency — never wraps the body, so SSE streams freely."""
    state: AppState = request.app.state.gateway
    host = (request.headers.get("host") or "").split(":")[0]
    if host not in LOCAL_HOSTS:
        raise GatewayAuthError(403)
    token = (request.headers.get("authorization") or "").removeprefix("Bearer ").strip()
    if not token or hash_token(token) != state.settings.proxy_token_hash:
        raise GatewayAuthError(401)


def runner_for(
    request: Request, protocol: str, request_id: str | None = None
) -> tuple[ChainRunner, ProtocolErrors, AppState]:
    state: AppState = request.app.state.gateway
    resolved_id = request_id or request.headers.get("x-request-id") or f"req_{pysecrets.token_hex(12)}"
    client_label = request.headers.get("x-client-label") or "unknown"
    meta = RequestMeta(protocol=protocol, client_label=client_label, request_id=resolved_id)
    runner = ChainRunner(state.session_factory, state.settings, meta, reuse=state.reuse, state=state)
    return runner, ProtocolErrors(protocol), state
