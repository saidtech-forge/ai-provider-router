"""Anthropic-compatible routes (contracts/anthropic-api.md)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from aiswap import engine
from aiswap.proxy.context import guard, runner_for
from aiswap.proxy.openai_routes import preflight
from aiswap.proxy.streaming import reuse_allowed, reused_response
from aiswap.proxy.translate import anthropic_request_to_payload

router = APIRouter(prefix="/v1", dependencies=[Depends(guard)])


@router.post("/messages/count_tokens")
async def count_tokens(request: Request) -> dict[str, int]:
    """Local estimate for clients (Claude Code) that size their context before sending."""
    body = await request.json()
    payload = anthropic_request_to_payload({**body, "max_tokens": 1})
    return {"input_tokens": engine.estimate_tokens_in(payload["messages"])}


@router.post("/messages")
async def messages(request: Request) -> Any:
    body = await request.json()
    request_id = body.get("metadata", {}).get("request_id") if isinstance(body.get("metadata"), dict) else None
    runner, errors, _state = runner_for(request, "anthropic", request_id=request_id)
    if request.app.state.gateway.settings.paused:
        return errors.paused()
    if not body.get("max_tokens"):
        return errors.bad_request("max_tokens is required")
    payload = anthropic_request_to_payload(body)
    hit = await runner.reusable(payload) if reuse_allowed(request) else None
    if hit is not None:
        return await reused_response(runner, hit, payload, stream=bool(body.get("stream")))
    preflight_error = await preflight(request, payload, errors)
    if preflight_error is not None:
        return preflight_error
    if body.get("stream"):
        return StreamingResponse(
            runner.stream(payload), media_type="text/event-stream", headers={"cache-control": "no-cache"}
        )
    return await runner.non_stream(payload)
