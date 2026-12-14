"""MCP endpoint for the tool relay. Reached only by the local `claude` CLI, at a one-time secret URL.

Not behind the proxy token (the CLI cannot send it); the 32-byte secret in the path and the loopback
Host check are the guard. Speaks the JSON-RPC subset the CLI uses over plain HTTP POST.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from aiswap import codex_relay, relay
from aiswap.proxy.context import LOCAL_HOSTS

router = APIRouter()


def _local(request: Request) -> bool:
    return (request.headers.get("host") or "").split(":")[0] in LOCAL_HOSTS


@router.post("/mcp/codex/{secret}", include_in_schema=False)
async def codex_relay_post(secret: str, request: Request) -> Response:
    if not _local(request) or secret not in codex_relay.SESSIONS:
        return JSONResponse({"error": "not found"}, status_code=404)
    body: Any = await request.json()
    if isinstance(body, list):
        replies = [r for r in [await codex_relay.handle_mcp(secret, m) for m in body] if r is not None]
        return JSONResponse(replies) if replies else Response(status_code=202)
    reply = await codex_relay.handle_mcp(secret, body)
    return JSONResponse(reply) if reply is not None else Response(status_code=202)


@router.post("/mcp/relay/{secret}", include_in_schema=False)
async def relay_post(secret: str, request: Request) -> Response:
    if not _local(request) or secret not in relay.SESSIONS:
        return JSONResponse({"error": "not found"}, status_code=404)
    body: Any = await request.json()
    gateway = request.app.state.gateway
    if isinstance(body, list):
        replies = [
            r for r in [await relay.handle_mcp(secret, m, gateway.session_factory, gateway.settings) for m in body]
            if r is not None
        ]
        return JSONResponse(replies) if replies else Response(status_code=202)
    reply = await relay.handle_mcp(secret, body, gateway.session_factory, gateway.settings)
    return JSONResponse(reply) if reply is not None else Response(status_code=202)


@router.get("/mcp/relay/{secret}", include_in_schema=False)
async def relay_get(secret: str) -> Response:
    return Response(status_code=405)  # no server-initiated stream: replies come in the POST responses


@router.delete("/mcp/relay/{secret}", include_in_schema=False)
async def relay_delete(secret: str) -> Response:
    return Response(status_code=200)
