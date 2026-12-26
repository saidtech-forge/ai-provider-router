"""OpenAI-compatible routes (contracts/openai-api.md)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from aiswap import catalog
from aiswap import router as pool_router
from aiswap.proxy.context import guard, runner_for
from aiswap.proxy.errors import ProtocolErrors
from aiswap.proxy.streaming import reuse_allowed, reused_response

router = APIRouter(prefix="/v1", dependencies=[Depends(guard)])


async def preflight(request: Request, payload: dict[str, Any], errors: ProtocolErrors) -> Any:
    state = request.app.state.gateway
    model = str(payload.get("model", ""))
    if not model:
        return errors.bad_request("model is required")
    async with state.session_factory() as session:
        try:
            entries = await pool_router.resolve_pool(session, model)
        except pool_router.NoPoolError:
            return errors.no_pool(model)
        account = await pool_router.pick_account(session, entries, set(), state.settings)
        await session.commit()  # cap-breach demotions/disable from pick_account persist
        if account is None:
            if await pool_router.waits_for_verification(session, entries):
                return errors.none_verified(model)
            return errors.all_cooling(state.settings.cooldown_default_s)
    return None


@router.post("/chat/completions")
async def chat_completions(request: Request) -> Any:
    runner, errors, _state = runner_for(request, "openai")
    if request.app.state.gateway.settings.paused:
        return errors.paused()
    payload = await request.json()
    hit = await runner.reusable(payload) if reuse_allowed(request) else None
    if hit is not None:
        return await reused_response(runner, hit, payload)
    preflight_error = await preflight(request, payload, errors)
    if preflight_error is not None:
        return preflight_error
    if payload.get("stream"):
        return StreamingResponse(
            runner.stream(payload), media_type="text/event-stream", headers={"cache-control": "no-cache"}
        )
    return await runner.non_stream(payload)


@router.post("/completions")
async def completions(request: Request) -> Any:
    runner, errors, _state = runner_for(request, "openai")
    if request.app.state.gateway.settings.paused:
        return errors.paused()
    payload = await request.json()
    if payload.get("stream"):
        return errors.bad_request("streaming /v1/completions is not supported; use /v1/chat/completions")
    prompt = payload.get("prompt")
    if isinstance(prompt, list):
        prompt = "\n".join(str(p) for p in prompt)
    if not prompt:
        return errors.bad_request("prompt is required")
    chat_payload = {
        "model": payload.get("model"),
        "messages": [{"role": "user", "content": str(prompt)}],
        "max_tokens": payload.get("max_tokens"),
    }
    result = await runner.non_stream(chat_payload)
    text = ""
    if result.get("choices"):
        message = result["choices"][0].get("message", {})
        text = message.get("content", "")
    return {
        "id": result.get("id", ""),
        "object": "text_completion",
        "model": payload.get("model"),
        "choices": [{"index": 0, "text": text, "finish_reason": "stop"}],
        "usage": result.get("usage", {}),
    }


@router.get("/models")
async def models(request: Request) -> dict[str, Any]:
    """Every model a caller can request, shaped for both OpenAI and Anthropic list clients."""
    _runner, _errors, state = runner_for(request, "openai")
    async with state.session_factory() as session:
        listed = await catalog.routable_models(session)
    return {
        "object": "list",
        "has_more": False,
        "data": [
            {
                "id": model_id,
                "object": "model",
                "type": "model",
                "owned_by": "aiswap",
                "display_name": display_name or model_id,
            }
            for model_id, display_name in listed
        ],
    }
