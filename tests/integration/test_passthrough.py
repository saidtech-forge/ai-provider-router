"""Pass-through: Claude Code's account channel reaches the Anthropic upstream untouched.

Unknown /v1/* and /api/* calls are forwarded as received; the proxy token stays local and a
connected Claude plan's setup-token is injected instead. Inference and the management API are
served by their own routes and never reach the mock upstream.
"""

from __future__ import annotations

import json
import socket
import threading
import time
from typing import Any

import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import select
from tests.conftest import TOKEN

from aiswap import secrets
from aiswap.models import Account

METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class MockAnthropic:
    """Stand-in for api.anthropic.com: records what arrived, answers `/stream` with SSE."""

    def __init__(self) -> None:
        self.seen: list[dict[str, Any]] = []
        self.port = _free_port()

    def start(self) -> str:
        app = FastAPI()

        @app.api_route("/{path:path}", methods=METHODS, include_in_schema=False)
        async def everything(request: Request, path: str) -> Any:
            self.seen.append(
                {
                    "method": request.method,
                    "path": f"/{path}",
                    "query": request.url.query,
                    "auth": request.headers.get("authorization"),
                    "x_api_key": request.headers.get("x-api-key"),
                    "beta": request.headers.get("anthropic-beta", ""),
                    "body": (await request.body()).decode("utf-8"),
                    "content_type": request.headers.get("content-type"),
                }
            )
            if path.endswith("/stream"):
                async def events() -> Any:
                    yield b"event: ping\n\n"
                    yield b'data: {"alive": true}\n\n'

                return StreamingResponse(events(), media_type="text/event-stream")
            if path.endswith("/unauthorized"):
                return JSONResponse(
                    {"type": "error", "error": {"type": "authentication_error", "message": "no auth"}},
                    status_code=401,
                )
            return JSONResponse({"ok": True, "path": f"/{path}", "method": request.method})

        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="error"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        deadline = time.monotonic() + 10
        while not getattr(server, "started", False) and time.monotonic() < deadline:
            time.sleep(0.05)
        return f"http://127.0.0.1:{self.port}"


@pytest.fixture()
def anthropic_upstream(monkeypatch):
    mock = MockAnthropic()
    url = mock.start()
    monkeypatch.setenv("AISWAP_ANTHROPIC_UPSTREAM", url)
    yield mock


async def _plan_account(session: Any, token: str | None) -> None:
    """A connected Claude plan account, with (or without) a `claude setup-token` in the store."""
    account = Account(provider="claude-cli", label="plan", kind="oauth_subscription", state="active")
    session.add(account)
    await session.commit()
    if token is not None:
        ref = secrets.set_secret(account.id, "oauth_access", token)
        account.secret_refs = json.dumps({"oauth_access": ref})
        await session.commit()


async def _disable_plan(session: Any) -> None:
    account = (await session.execute(select(Account))).scalars().one()
    account.state = "disabled"
    account.disabled_reason = "manually disabled"
    await session.commit()


async def test_unknown_api_path_reaches_anthropic(app_client, anthropic_upstream):
    client, _sm = app_client
    reply = await client.get("/api/hello")
    assert reply.status_code == 200
    assert reply.json() == {"ok": True, "path": "/api/hello", "method": "GET"}
    assert anthropic_upstream.seen == [
        {"method": "GET", "path": "/api/hello", "query": "", "auth": None, "x_api_key": None,
         "beta": "", "body": "", "content_type": None}
    ]
    assert all(TOKEN not in (entry["auth"] or "") for entry in anthropic_upstream.seen)


async def test_setup_token_is_injected_and_the_proxy_token_stays_local(app_client, anthropic_upstream, session):
    client, _sm = app_client
    await _plan_account(session, "oauth-token-123")
    reply = await client.post("/v1/experimental/endpoint?x=1", json={"hello": "world"})
    assert reply.status_code == 200
    assert reply.json() == {"ok": True, "path": "/v1/experimental/endpoint", "method": "POST"}
    [entry] = anthropic_upstream.seen
    assert entry["auth"] == "Bearer oauth-token-123"
    assert entry["query"] == "x=1"
    assert json.loads(entry["body"]) == {"hello": "world"}
    assert "oauth-2025-04-04" in entry["beta"]
    assert all(TOKEN not in (entry["auth"] or "") for entry in anthropic_upstream.seen)


async def test_setup_token_of_a_disabled_plan_is_not_used(app_client, anthropic_upstream, session):
    client, _sm = app_client
    await _plan_account(session, "oauth-token-123")
    await _disable_plan(session)
    reply = await client.get("/api/hello")
    assert reply.status_code == 200
    assert anthropic_upstream.seen[0]["auth"] is None


async def test_stream_reaches_anthropic(app_client, anthropic_upstream):
    client, _sm = app_client
    reply = await client.get("/api/remote-control/stream")
    assert reply.status_code == 200
    assert reply.headers["content-type"].startswith("text/event-stream")
    assert "event: ping" in reply.text and '"alive": true' in reply.text
    assert anthropic_upstream.seen[0]["path"] == "/api/remote-control/stream"


async def test_inference_is_routed_not_passed_through(app_client, anthropic_upstream):
    client, _sm = app_client
    reply = await client.post("/v1/messages", json={"model": "anything", "max_tokens": 5, "messages": []})
    assert reply.status_code == 404  # the gateway's own model_not_found envelope
    body = reply.json()
    assert "ok" not in body  # the mock upstream never answered this
    assert anthropic_upstream.seen == []


async def test_count_tokens_is_routed_not_passed_through(app_client, anthropic_upstream, session, mock_server):
    client, _sm = app_client
    from tests.conftest import seed_account

    await seed_account(session, mock_server, "acc", "key-ok", 1, group=None)
    reply = await client.post(
        "/v1/messages/count_tokens", json={"messages": [{"role": "user", "content": "hi"}]}
    )
    assert reply.status_code == 200
    assert reply.json()["input_tokens"] >= 0
    assert anthropic_upstream.seen == []


async def test_management_api_is_not_passed_through(app_client, anthropic_upstream):
    client, _sm = app_client
    reply = await client.get("/api/status")
    assert reply.status_code == 200
    assert "ok" not in reply.json()
    assert anthropic_upstream.seen == []


async def test_anthropic_error_envelope_passes_back(app_client, anthropic_upstream):
    client, _sm = app_client
    reply = await client.get("/v1/something/unauthorized")
    assert reply.status_code == 401
    assert reply.json() == {"type": "error", "error": {"type": "authentication_error", "message": "no auth"}}


async def test_unreachable_upstream_answers_a_clear_error(app_client, monkeypatch):
    client, _sm = app_client
    monkeypatch.setenv("AISWAP_ANTHROPIC_UPSTREAM", "http://127.0.0.1:1")
    reply = await client.post("/v1/experimental/endpoint", json={})
    assert reply.status_code == 502
    assert "unreachable" in reply.json()["error"]["message"]
