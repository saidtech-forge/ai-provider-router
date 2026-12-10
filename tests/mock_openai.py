"""Local stand-in for auth.openai.com and chatgpt.com/backend-api/codex.

Device sign-in: an unapproved poll answers 403, approving it returns an authorization code the
token endpoint swaps for tokens. Behaviour by model on POST /backend-api/codex/responses:
- gpt-text   -> "hello" streamed in two deltas, then response.completed with usage
- gpt-tool   -> text, then a function_call whose arguments arrive in pieces
- gpt-limit  -> HTTP 429 with the ChatGPT usage-limit error code
- gpt-failed -> response.failed inside the stream
"""

from __future__ import annotations

import json
import socket
import threading
import time
from typing import Any
from urllib.parse import parse_qsl

import jwt
import uvicorn
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

ISSUER = "https://auth.openai.com"
KID = "test-key"


def _sse(event: dict[str, Any]) -> str:
    return f"event: {event['type']}\ndata: {json.dumps(event)}\n\n"


class MockOpenAI:
    def __init__(self) -> None:
        self.private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.base_url = ""
        self.user_code = "CODE-1"
        self.device_auth_id = "dev-1"
        self.interval = "1"
        self.approved = False
        self.exchange_error = False
        self.email = "owner@example.com"
        self.subject = "user-123"
        self.account_id = "acct-1"
        self.plan = "plus"
        self.refresh_calls = 0
        self.current_refresh = "rt-1"
        self.reject_refresh = False
        self.requests: list[dict[str, Any]] = []
        self.revoked: list[str] = []

    def _access_token(self, number: int) -> str:
        claims = {
            "iss": ISSUER,
            "sub": self.subject,
            "email": self.email,
            "exp": int(time.time()) + 3600,
            "https://api.openai.com/auth": {
                "chatgpt_account_id": self.account_id,
                "chatgpt_plan_type": self.plan,
                "chatgpt_data_residency": "us",
            },
        }
        return jwt.encode(claims, self.private_key, algorithm="RS256", headers={"kid": KID})

    def _tokens(self, number: int) -> dict[str, Any]:
        return {
            "access_token": self._access_token(number),
            "refresh_token": self.current_refresh,
            "token_type": "Bearer",
            "expires_in": 3600,
        }

    def build(self) -> FastAPI:
        app = FastAPI()
        mock = self

        @app.post("/api/accounts/deviceauth/usercode")
        async def device_code(request: Request) -> dict[str, str]:
            body = await request.json()
            assert body.get("client_id"), "a client id is required"
            return {"user_code": mock.user_code, "device_auth_id": mock.device_auth_id, "interval": mock.interval}

        @app.post("/api/accounts/deviceauth/token")
        async def device_poll(request: Request) -> JSONResponse:
            body = await request.json()
            if body.get("device_auth_id") != mock.device_auth_id or body.get("user_code") != mock.user_code:
                return JSONResponse({"error": "not_found"}, status_code=404)
            if not mock.approved:
                return JSONResponse({"error": "authorization_pending"}, status_code=403)
            return JSONResponse({"authorization_code": "ac-1", "code_verifier": "cv-1"})

        @app.post("/oauth/token")
        async def token(request: Request) -> JSONResponse:
            form = dict(parse_qsl((await request.body()).decode()))
            if form.get("grant_type") == "authorization_code":
                if mock.exchange_error:
                    return JSONResponse({"error": "invalid_grant"}, status_code=400)
                assert form.get("code") == "ac-1" and form.get("code_verifier") == "cv-1"
                assert form.get("redirect_uri") == "https://auth.openai.com/deviceauth/callback"
                mock.current_refresh = "rt-1"
                return JSONResponse(mock._tokens(1))
            mock.refresh_calls += 1
            if mock.reject_refresh or form.get("refresh_token") != mock.current_refresh:
                return JSONResponse(
                    {"error": "invalid_grant", "error_description": "refresh_token_reused"}, status_code=400
                )
            number = mock.refresh_calls + 1
            mock.current_refresh = f"rt-{number}"
            return JSONResponse(mock._tokens(number))

        @app.post("/oauth/revoke")
        async def revoke(request: Request) -> JSONResponse:
            mock.revoked.append(dict(parse_qsl((await request.body()).decode())).get("token", ""))
            return JSONResponse({})

        @app.get("/backend-api/codex/models")
        async def models(request: Request) -> dict[str, Any]:
            assert request.headers.get("chatgpt-account-id") == mock.account_id
            return {"models": [{"id": "gpt-text"}, {"id": "gpt-tool"}]}

        @app.post("/backend-api/codex/responses")
        async def responses(request: Request) -> Any:
            body = await request.json()
            mock.requests.append(
                {
                    "body": body,
                    "auth": request.headers.get("authorization", ""),
                    "account": request.headers.get("chatgpt-account-id", ""),
                    "originator": request.headers.get("originator", ""),
                }
            )
            model = body.get("model")
            if model == "gpt-limit":
                return JSONResponse(
                    {"error": {"code": "subscription_sharing_usage_limit_exceeded", "message": "limit"}},
                    status_code=429,
                )

            async def gen() -> Any:
                if model == "gpt-failed":
                    yield _sse({"type": "response.failed", "response": {"error": {"code": "server_error"}}})
                    return
                yield _sse({"type": "response.created", "response": {}})
                yield _sse({"type": "response.output_text.delta", "delta": "hel"})
                yield _sse({"type": "response.output_text.delta", "delta": "lo"})
                if model == "gpt-tool":
                    item = {"type": "function_call", "id": "fc_1", "call_id": "call_9", "name": "get_weather"}
                    yield _sse({"type": "response.output_item.added", "output_index": 1, "item": item})
                    for piece in ('{"city": ', '"Cairo"}'):
                        yield _sse(
                            {"type": "response.function_call_arguments.delta", "item_id": "fc_1", "delta": piece}
                        )
                usage = {
                    "input_tokens": 11,
                    "output_tokens": 3,
                    "total_tokens": 14,
                    "input_tokens_details": {"cached_tokens": 2},
                }
                yield _sse({"type": "response.completed", "response": {"usage": usage}})

            return StreamingResponse(gen(), media_type="text/event-stream")

        return app

    def start(self) -> str:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        self._server = uvicorn.Server(uvicorn.Config(self.build(), host="127.0.0.1", port=port, log_level="error"))
        self._thread = threading.Thread(target=self._server.run, daemon=True)
        self._thread.start()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if getattr(self._server, "started", False):
                self.base_url = f"http://127.0.0.1:{port}"
                return self.base_url
            time.sleep(0.05)
        msg = "mock openai failed to start"
        raise RuntimeError(msg)

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=5)
