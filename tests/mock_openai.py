"""Local stand-in for auth.openai.com and api.openai.com (sign-in, token rotation, models, Responses).

Behaviour by model slug on POST /v1/responses:
- gpt-text   → "hello" streamed in two deltas, then response.completed with usage
- gpt-tool   → text, then a function_call whose arguments arrive in pieces
- gpt-limit  → HTTP 429 with the ChatGPT usage-limit error code
- gpt-failed → response.failed inside the stream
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
        self.nonce = ""
        self.scope = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
        self.email = "owner@example.com"
        self.subject = "user-123"
        self.issued_client_id = "oaiapp_test"
        self.refresh_calls = 0
        self.current_refresh = "rt-1"
        self.reject_refresh = False
        self.requests: list[dict[str, Any]] = []
        self.revoked: list[str] = []
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None

    def _id_token(self, client_id: str) -> str:
        claims = {
            "iss": ISSUER,
            "aud": client_id,
            "sub": self.subject,
            "email": self.email,
            "nonce": self.nonce,
            "exp": int(time.time()) + 3600,
        }
        return jwt.encode(claims, self.private_key, algorithm="RS256", headers={"kid": KID})

    def build(self) -> FastAPI:
        app = FastAPI()
        mock = self

        @app.get("/.well-known/openid-configuration")
        async def discovery() -> dict[str, str]:
            return {"jwks_uri": f"{mock.base_url}/jwks", "revocation_endpoint": f"{mock.base_url}/revoke"}

        @app.get("/jwks")
        async def jwks() -> dict[str, Any]:
            jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(mock.private_key.public_key()))
            return {"keys": [{**jwk, "kid": KID, "alg": "RS256", "use": "sig"}]}

        @app.post("/token")
        async def token(request: Request) -> JSONResponse:
            form = dict(parse_qsl((await request.body()).decode()))
            if form.get("grant_type") == "authorization_code":
                client_id = str(form["client_id"])
                mock.current_refresh = "rt-1"
                return JSONResponse(
                    {
                        "access_token": "at-1",
                        "refresh_token": mock.current_refresh,
                        "id_token": mock._id_token(client_id),
                        "token_type": "Bearer",
                        "expires_in": 3600,
                        "scope": mock.scope,
                    }
                )
            mock.refresh_calls += 1
            if mock.reject_refresh or form.get("refresh_token") != mock.current_refresh:
                return JSONResponse(
                    {"error": "invalid_grant", "error_description": "refresh_token_reused"}, status_code=400
                )
            number = mock.refresh_calls + 1
            mock.current_refresh = f"rt-{number}"
            return JSONResponse(
                {"access_token": f"at-{number}", "refresh_token": mock.current_refresh, "expires_in": 3600}
            )

        @app.post("/revoke")
        async def revoke(request: Request) -> JSONResponse:
            mock.revoked.append(dict(parse_qsl((await request.body()).decode())).get("token", ""))
            return JSONResponse({})

        @app.get("/v1/models")
        async def models() -> dict[str, Any]:
            return {
                "models": [
                    {"slug": "gpt-text", "display_name": "GPT Text", "visibility": "list"},
                    {"slug": "gpt-tool", "display_name": "GPT Tool", "visibility": "list"},
                    {"slug": "gpt-hidden", "display_name": "Hidden", "visibility": "hide"},
                ]
            }

        @app.post("/v1/responses")
        async def responses(request: Request) -> Any:
            body = await request.json()
            mock.requests.append({"body": body, "auth": request.headers.get("authorization", "")})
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
