"""FastAPI app factory: routes with dependency guards (streaming-safe), management API, static SPA."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from aiswap.proxy import anthropic_routes, oauth_routes, openai_routes, relay_routes
from aiswap.proxy.context import AppState, GatewayAuthError
from aiswap.proxy.streaming import GatewayError

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1", "[::1]"}


def _spa_response(state: AppState, asset_path: str | None, host: str = "") -> Response:
    """Serve the SPA; inject the loopback proxy token so the dashboard never needs a paste.

    Reachable only from loopback with an approved Host header. The port is loopback-only, which
    keeps remote hosts out; another local user can still reach it, so the token is only as safe as
    the machine. The API never returns the token; only this page carries it.
    """
    if host and host.split(":")[0] not in LOCAL_HOSTS:  # a DNS-rebinding page cannot read the token
        return JSONResponse({"detail": "forbidden"}, status_code=403)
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
    injection = f"<script>window.__AISWAP_TOKEN__={json.dumps(token)}</script>"
    html = html.replace("<head>", "<head>\n    " + injection, 1)
    # hashed asset names + no-cache shell: stale tabs always fetch the fresh bundle map
    return Response(html, media_type="text/html", headers={"Cache-Control": "no-cache"})


def create_app(state: AppState, scan_on_start: bool = False, enable_jobs: bool = False) -> FastAPI:
    import asyncio  # noqa: PLC0415
    from contextlib import asynccontextmanager

    async def first_refresh() -> None:
        from aiswap.service.jobs import logger, refresh_catalog_job  # noqa: PLC0415

        try:
            await refresh_catalog_job(state.session_factory)
        except Exception as exc:  # noqa: BLE001 - first-refresh failure must not stop serving
            logger.warning("initial catalog refresh failed: %s", exc)

    async def import_found_credentials() -> None:
        from aiswap import discovery  # noqa: PLC0415
        from aiswap.notifier import notify  # noqa: PLC0415

        result = await asyncio.to_thread(discovery.scan)
        async with state.session_factory() as session:
            imported = await discovery.import_new(session, result)
            await session.commit()
            if imported:
                await notify(
                    session,
                    kind="system",
                    title=f"PC scan: imported {len(imported)} credential(s)",
                    detail=", ".join(sorted({c.label for c in imported})),
                )
                await session.commit()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        # The port answers first: the first catalog refresh and the PC scan can take a minute on a
        # cold start, and a client waiting on 127.0.0.1 should not wait for them.
        tasks: list[Any] = []
        if enable_jobs:
            from aiswap import cli_watch  # noqa: PLC0415
            from aiswap.service.jobs import start_jobs, stop_jobs  # noqa: PLC0415

            tasks = start_jobs(
                state.session_factory,
                state.settings.refresh_schedule_hours,
                state.settings.retention_days,
            )
            tasks.append(asyncio.create_task(cli_watch.loop(state.session_factory, lambda: state.settings)))
            tasks.append(asyncio.create_task(first_refresh()))
        if scan_on_start:
            tasks.append(asyncio.create_task(import_found_credentials()))
        yield
        from aiswap import relay  # noqa: PLC0415

        for session in list(relay.SESSIONS.values()):  # no claude processes outlive the gateway
            relay._close(session)
        if tasks:
            from aiswap.service.jobs import stop_jobs  # noqa: PLC0415

            await stop_jobs(tasks)

    app = FastAPI(title="aiswap", version="0.1.0", docs_url=None, redoc_url=None, lifespan=lifespan)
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
    app.include_router(oauth_routes.router)
    app.include_router(relay_routes.router)

    from aiswap.api.management import router as management_router  # noqa: PLC0415

    app.include_router(management_router)

    from aiswap.proxy.passthrough import router as passthrough_router  # noqa: PLC0415

    # Unmatched /v1/* and /api/* reach Anthropic untouched (Claude Code's account channel).
    # Registered after every specific route so only what the gateway does not serve is carried.
    app.include_router(passthrough_router)

    @app.get("/healthz")
    async def healthz() -> dict[str, bool]:
        return {"ok": True}

    assets_dir = state.static_dir / "assets" if state.static_dir else None
    if assets_dir and assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="spa-assets")

    @app.get("/", include_in_schema=False, response_model=None)
    async def spa_index(request: Request) -> Response:
        return _spa_response(state, None, request.headers.get("host", ""))

    @app.get("/{full_path:path}", include_in_schema=False, response_model=None)
    async def spa_fallback(request: Request, full_path: str) -> Response:
        return _spa_response(state, full_path or None, request.headers.get("host", ""))

    return app
