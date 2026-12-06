"""Anthropic-compatible routes (contracts/anthropic-api.md)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select

from aiswap.models import CatalogEntry
from aiswap.proxy.context import guard, runner_for
from aiswap.proxy.openai_routes import preflight
from aiswap.proxy.translate import anthropic_request_to_payload

router = APIRouter(prefix="/v1", dependencies=[Depends(guard)])


@router.post("/messages")
async def messages(request: Request) -> Any:
    body = await request.json()
    request_id = body.get("metadata", {}).get("request_id") if isinstance(body.get("metadata"), dict) else None
    runner, errors, _state = runner_for(request, "anthropic", request_id=request_id)
    if not body.get("max_tokens"):
        return errors.bad_request("max_tokens is required")
    payload = anthropic_request_to_payload(body)
    preflight_error = await preflight(request, payload, errors)
    if preflight_error is not None:
        return preflight_error
    if body.get("stream"):
        return StreamingResponse(
            runner.stream(payload), media_type="text/event-stream", headers={"cache-control": "no-cache"}
        )
    return await runner.non_stream(payload)


@router.get("/models")
async def models(request: Request) -> dict[str, Any]:
    _runner, _errors, state = runner_for(request, "anthropic")
    async with state.session_factory() as session:
        catalog = (
            await session.execute(select(CatalogEntry).where(CatalogEntry.status != "retired"))
        ).scalars().all()
    return {
        "data": [
            {
                "type": "model",
                "id": f"{entry.provider}/{entry.model_id}",
                "display_name": entry.display_name or entry.model_id,
            }
            for entry in catalog
        ]
    }
