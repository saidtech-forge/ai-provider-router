"""FastAPI app factory: routes with dependency guards (streaming-safe), management API, static SPA."""

from __future__ import annotations

import json

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from aiswap.proxy import anthropic_routes, openai_routes
from aiswap.proxy.context import AppState, GatewayAuthError
from aiswap.proxy.streaming import GatewayError


def _spa_response(state: AppState, asset_path: str | None) -> Response:
    """Serve the SPA; inject the loopback proxy token so the dashboard never needs a paste.

    Reachable only from loopback with an approved Host header — the same trust boundary
    as the dashboard itself; other Windows users or remote hosts cannot reach it.
    """
    if state.static_dir is None or not (state.static_dir / "index.html").exists():
        return JSONResponse({"detail": "dashboard not built"}, status_code=404)
    if asset_path:
        target = (state.static_dir / asset_path).resolve()
        try:
            target.relative_to(state.static_dir.resolve())
        except ValueError:
            return JSONResponse({"detail": "forbidden"}, status_code=403)
        if target.is_file():
            return FileResponse(target)
        return JSONResponse({"detail": "not found"}, status_code=404)
    html = (state.static_dir / "index.html").read_text(encoding="utf-8")
    token = state.spa_token() or ""
    injection = f'<script>window.__AISWAP_TOKEN__={json.dumps(token)}</script>'
    html = html.replace("<head>", "<head>\n    " + injection, 1)
    return Response(html, media_type="text/html")


def create_app(state: AppState, scan_on_start: bool = False) -> FastAPI:
    app = FastAPI(title="aiswap", version="0.1.0", docs_url=None, redoc_url=None)
    app.state.gateway = state

    @app.exception_handler(GatewayError)
    async def _gateway_error(_request: Request, exc: GatewayError) -> JSONResponse:
        return exc.response

    @app.exception_handler(GatewayAuthError)
    async def _gateway_auth_error(request: Request, exc: GatewayAuthError) -> JSONResponse:
        if exc.status == 403:
            return JSONResponse({"detail": "loopback only"}, status_code=403)
        from aiswap.proxy.errors import ProtocolErrors  # noqa: PLC0415

        protocol = "anthropic" if request.url.path.startswith("/v1/messages") else "openai"
        return ProtocolErrors(protocol).unauthorized()

    app.include_router(openai_routes.router)
    app.include_router(anthropic_routes.router)

    from aiswap.api.management import router as management_router  # noqa: PLC0415

    app.include_router(management_router)

    @app.get("/healthz")
    async def healthz() -> dict[str, bool]:
        return {"ok": True}

    assets_dir = state.static_dir / "assets" if state.static_dir else None
    if assets_dir and assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="spa-assets")

    @app.get("/", include_in_schema=False, response_model=None)
    async def spa_index() -> Response:
        return _spa_response(state, None)

    @app.get("/{full_path:path}", include_in_schema=False, response_model=None)
    async def spa_fallback(full_path: str) -> Response:
        return _spa_response(state, full_path or None)

    return app
