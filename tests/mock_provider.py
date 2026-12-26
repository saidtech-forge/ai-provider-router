"""In-process OpenAI-compatible mock provider server (constitution: mocks only at the network boundary).

Behavior is keyed by Authorization key and model name:
- key `key-ratelimit` → 429 + Retry-After 60
- key `key-servererr` → 500
- model `mock-stall-stream` → one delta, then hang (idle/first-byte timeout tests)
- model `mock-slow-args` → two deltas, 0.8 s of silence (a tool call being written), then the rest
- model `mock-lingering-finish` → text and the finish reason, then the stream never ends
- model `mock-die-stream` → deltas then abrupt close (mid-stream failure → partial path)
- model `mock-truncated` → a non-stream answer cut off by max_tokens (finish_reason "length")
- otherwise → normal completion (non-stream JSON / SSE stream with usage)
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from typing import Any

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse


def _chunk(model: str, delta: dict, finish: str | None = None, usage: dict | None = None) -> str:
    body: dict[str, Any] = {
        "id": "chatcmpl-mock",
        "object": "chat.completion.chunk",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
    }
    if usage is not None:
        body["usage"] = usage
    return f"data: {json.dumps(body)}\n\n"


_CALL = {"index": 0, "id": "call_1", "type": "function"}


def _tool_response(model: str, body: dict[str, Any]) -> Any:
    """Text, then one tool call whose arguments arrive in pieces; finishes with tool_calls."""
    if not body.get("stream"):
        return JSONResponse(
            {
                "id": "chatcmpl-tool",
                "object": "chat.completion",
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "message": {
                            "role": "assistant",
                            "content": "checking ",
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {"name": "get_weather", "arguments": '{"city": "Cairo"}'},
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ],
                "usage": {"prompt_tokens": 5, "completion_tokens": 7, "total_tokens": 12},
            }
        )

    async def gen() -> Any:
        yield _chunk(model, {"role": "assistant", "content": ""})
        yield _chunk(model, {"content": "checking "})
        first = {**_CALL, "function": {"name": "get_weather", "arguments": ""}}
        yield _chunk(model, {"tool_calls": [first]})
        yield _chunk(model, {"tool_calls": [{"index": 0, "function": {"arguments": '{"city": '}}]})
        yield _chunk(model, {"tool_calls": [{"index": 0, "function": {"arguments": '"Cairo"}'}}]})
        yield _chunk(model, {}, finish="tool_calls")
        yield _chunk(model, {}, usage={"prompt_tokens": 9, "completion_tokens": 4, "total_tokens": 13})
        yield "data: [DONE]\n\n"

    return StreamingResponse(gen(), media_type="text/event-stream")


def build_mock_app(models: list[Any] | None = None, seen: list[dict[str, Any]] | None = None) -> FastAPI:
    app = FastAPI()
    listed = [
        model if isinstance(model, dict) else {"id": model, "object": "model"} for model in (models or ["mock-ok"])
    ]

    @app.post("/chat/completions")
    @app.post("/v1/chat/completions")
    async def chat(request: Request) -> Any:
        auth = request.headers.get("authorization", "")
        body = await request.json()
        if seen is not None:
            seen.append(body)
        model = body.get("model", "mock-ok")
        if auth.endswith("key-ratelimit"):
            return JSONResponse(
                {"error": {"message": "rate limited"}},
                status_code=429,
                headers={"retry-after": "60"},
            )
        if auth.endswith("key-nobalance"):
            return JSONResponse(
                {"error": {"code": "1113", "message": "Insufficient balance or no resource package. Please recharge."}},
                status_code=429,
            )
        if auth.endswith("key-servererr"):
            return JSONResponse({"error": {"message": "boom"}}, status_code=500)
        if model.startswith("missing-"):
            return JSONResponse(
                {
                    "error": {
                        "message": f"The model `{model}` does not exist",
                        "type": "invalid_request_error",
                        "code": "model_not_found",
                    }
                },
                status_code=404,
            )
        if model == "mock-tool":
            return _tool_response(model, body)
        if model == "mock-echo":
            return JSONResponse(
                {
                    "id": "chatcmpl-echo",
                    "object": "chat.completion",
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": json.dumps(body)},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                }
            )
        if model == "mock-truncated":
            return JSONResponse(
                {
                    "id": "chatcmpl-cut",
                    "object": "chat.completion",
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": "hello fro"},
                            "finish_reason": "length",
                        }
                    ],
                    "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
                }
            )
        if body.get("stream"):

            async def gen() -> Any:
                yield _chunk(model, {"role": "assistant", "content": ""})
                yield _chunk(model, {"content": "hel"})
                if model == "mock-slow-args":
                    await asyncio.sleep(0.8)  # a large tool argument written in silence, then sent in one piece
                if model == "mock-die-stream":
                    yield _chunk(model, {"content": "lo"})
                    raise RuntimeError("connection reset by peer")  # abrupt mid-stream death
                yield _chunk(model, {"content": "lo"})
                if model == "mock-stall-stream":
                    await asyncio.sleep(30)
                yield _chunk(model, {}, finish="stop")
                if model == "mock-lingering-finish":
                    await asyncio.sleep(30)  # the answer is complete; usage and [DONE] never come
                yield _chunk(
                    model,
                    {},
                    usage={"prompt_tokens": 9, "completion_tokens": 2, "total_tokens": 11},
                )
                yield "data: [DONE]\n\n"

            return StreamingResponse(gen(), media_type="text/event-stream")
        if model == "mock-hang":
            await asyncio.sleep(30)
        return JSONResponse(
            {
                "id": "chatcmpl-mock",
                "object": "chat.completion",
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "hello from mock"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 5, "completion_tokens": 7, "total_tokens": 12},
            }
        )

    @app.get("/v1/models")
    @app.get("/models")
    async def list_models() -> dict[str, Any]:
        return {"object": "list", "data": listed}

    @app.post("/api/show")
    async def show(request: Request) -> Any:
        """Ollama's model details: capabilities and context length."""
        name = (await request.json()).get("model", "")
        if name.startswith("missing"):
            return JSONResponse({"error": "model not found"}, status_code=404)
        if name.startswith("retired"):
            return JSONResponse({"error": f"{name} was retired on June 16, 2026."}, status_code=410)
        caps = ["completion", "tools", "thinking"] if "think" in name else ["completion"]
        return {"capabilities": caps, "model_info": {"general.architecture": "x", "x.context_length": 131072}}

    return app


class MockProvider:
    def __init__(self, models: list[Any] | None = None) -> None:
        self.models = models or ["mock-ok"]
        self.seen: list[dict[str, Any]] = []  # the request bodies the provider was asked to answer
        self.base_url = ""
        self.port = 0
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None

    def start(self) -> str:
        import socket

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        config = uvicorn.Config(
            build_mock_app(self.models, self.seen), host="127.0.0.1", port=self.port, log_level="error"
        )
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)
        self._thread.start()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if getattr(self._server, "started", False):
                self.base_url = f"http://127.0.0.1:{self.port}"
                break
            time.sleep(0.05)
        return self.base_url

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=5)
