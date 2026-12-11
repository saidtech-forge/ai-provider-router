"""Anthropic pass-through: Claude Code's account channel reaches api.anthropic.com untouched.

Claude Code pointed at this gateway (ANTHROPIC_BASE_URL) sends every Anthropic request here.
Inference (/v1/messages, /v1/messages/count_tokens) is routed through the pools; every other
/v1/* and /api/* call is forwarded as received, so /remote-control, cloud review, the
feature-flag service and endpoints this gateway has never heard of keep working exactly as
when the CLI talks to Anthropic directly.

Auth: the proxy token never leaves the machine. When a Claude plan account holds a
`claude setup-token` (oauth_access in the credential store), that token is injected as the
channel credential — the same credential the CLI itself would send. Without one,
unauthenticated endpoints still work; authenticated ones get Anthropic's own 401.
"""

from __future__ import annotations

import asyncio
import os

import httpx
from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import select
from starlette.background import BackgroundTask

from aiswap import claude_cli
from aiswap.models import Account
from aiswap.proxy.context import AppState, guard

# States that cannot serve the account channel. Inference states (cooling, quota_exhausted…)
# do not matter here: the account channel is not inference.
DEAD_STATES = ("unverified", "disabled", "unsupported")

router = APIRouter(dependencies=[Depends(guard)])

DEFAULT_UPSTREAM = "https://api.anthropic.com"

# Request headers that belong to this hop or must be re-set here, never forwarded.
_REQUEST_SKIP = frozenset(
    {
        "host",
        "content-length",
        "connection",
        "keep-alive",
        "transfer-encoding",
        "te",
        "upgrade",
        "trailer",
        "proxy-authorization",
        "proxy-authenticate",
        "accept-encoding",  # httpx negotiates its own compression for aiter_raw
        "authorization",  # the proxy token stays local
        "x-api-key",
    }
)
_RESPONSE_SKIP = frozenset(
    {"connection", "keep-alive", "transfer-encoding", "content-length", "te", "trailer"}
)

_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]


def upstream() -> str:
    """The real Anthropic API; tests point this at a local mock."""
    return os.environ.get("AISWAP_ANTHROPIC_UPSTREAM") or DEFAULT_UPSTREAM


async def channel_token(state: AppState) -> str | None:
    """A connected Claude plan's setup-token, for the account channel; None when none is held."""

    async with state.session_factory() as session:
        accounts = (
            (
                await session.execute(
                    select(Account)
                    .where(Account.provider == claude_cli.PROVIDER, Account.state.not_in(DEAD_STATES))
                    .order_by(Account.id)
                )
            )
            .scalars()
            .all()
        )
    for account in accounts:
        token = await asyncio.to_thread(claude_cli.saved_token, account)
        if token:
            return token
    return None


async def _close(response: httpx.Response, client: httpx.AsyncClient) -> None:
    await response.aclose()
    await client.aclose()


def _unreachable(protocol_hint: str) -> JSONResponse:
    return JSONResponse(
        {"error": {"type": "api_error", "message": f"anthropic unreachable ({protocol_hint})"}},
        status_code=502,
    )


@router.api_route("/v1/{path:path}", methods=_METHODS, include_in_schema=False)
@router.api_route("/api/{path:path}", methods=_METHODS, include_in_schema=False)
async def forward(request: Request, path: str) -> Response:
    """Carry one Anthropic request as received and stream the answer back, headers and all."""
    state: AppState = request.app.state.gateway
    headers = {k: v for k, v in request.headers.items() if k.lower() not in _REQUEST_SKIP}
    token = await channel_token(state)
    if token:
        headers["authorization"] = f"Bearer {token}"
        beta = request.headers.get("anthropic-beta", "")
        headers["anthropic-beta"] = f"{beta}, oauth-2025-04-04" if beta else "oauth-2025-04-04"
    url = f"{upstream()}{request.url.path}"  # the original path, /v1/* and /api/* preserved
    if request.url.query:
        url += f"?{request.url.query}"
    body = await request.body()
    timeout = httpx.Timeout(
        connect=state.settings.timeout_connect_s,
        read=state.settings.timeout_idle_s + 300,  # account-channel streams idle between events
        write=60,
        pool=60,
    )
    client = httpx.AsyncClient(timeout=timeout, follow_redirects=False)
    upstream_request = client.build_request(request.method, url, headers=headers, content=body)
    try:
        upstream_response = await client.send(upstream_request, stream=True)
    except httpx.HTTPError:
        await client.aclose()
        return _unreachable(f"{request.method} {request.url.path}")
    response_headers = {
        k: v for k, v in upstream_response.headers.items() if k.lower() not in _RESPONSE_SKIP
    }
    return StreamingResponse(
        upstream_response.aiter_raw(),
        status_code=upstream_response.status_code,
        headers=response_headers,
        background=BackgroundTask(_close, upstream_response, client),
    )
