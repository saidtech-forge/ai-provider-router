"""FastAPI app factory: routes with dependency guards (streaming-safe), management API, static SPA."""

from __future__ import annotations

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from aiswap.proxy import anthropic_routes, openai_routes
from aiswap.proxy.context import AppState, GatewayAuthError
from aiswap.proxy.streaming import GatewayError


def create_app(state: AppState, scan_on_start: bool = False) -> FastAPI:
    app = FastAPI(title="aiswap", version="0.1.0", docs_url=None, redoc_url=None)
    app.state.gateway = state

    if scan_on_start:
        from aiswap.discovery import import_new  # noqa: PLC0415
        from aiswap.discovery import scan as pc_scan
        from aiswap.notifier import notify  # noqa: PLC0415

        async def _startup_scan() -> None:
            result = pc_scan()
            async with state.session_factory() as session:
                imported = await import_new(session, result)
                await session.commit()
                if imported:
                    await notify(
                        session,
                        kind="system",
                        title=f"PC scan: imported {len(imported)} credential(s)",
                        detail=", ".join(sorted({c.provider for c in imported})),
                    )
                    await session.commit()

        from starlette.concurrency import run_in_threadpool  # noqa: PLC0415,F401

        @app.on_event("startup")
        async def _run_scan() -> None:
            await _startup_scan()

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

    if state.static_dir is not None and (state.static_dir / "index.html").exists():
        app.mount("/", StaticFiles(directory=str(state.static_dir), html=True), name="spa")

    @app.get("/{full_path:path}", include_in_schema=False, response_model=None)
    async def spa_fallback(full_path: str) -> FileResponse | JSONResponse:
        if state.static_dir and (state.static_dir / "index.html").exists():
            return FileResponse(state.static_dir / "index.html")
        return JSONResponse({"detail": "dashboard not built"}, status_code=404)

    return app
