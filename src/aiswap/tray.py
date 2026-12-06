"""System tray icon with embedded gateway (Windows-first, research R7)."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any

from aiswap import db as aiswap_db
from aiswap.config import Settings
from aiswap.proxy.app import create_app
from aiswap.proxy.context import AppState


def run_tray() -> None:
    import pystray

    session_factory = aiswap_db.get_sessionmaker()

    async def _prepare() -> tuple[AppState, int]:
        await aiswap_db.init_db(aiswap_db.get_engine())
        async with session_factory() as session:
            settings = await Settings.load(session)
        state = AppState(session_factory, settings, static_dir=Path(__file__).parent / "static")
        return state, settings.port

    state, port = asyncio.run(_prepare())
    application = create_app(state)

    import uvicorn

    server = uvicorn.Server(uvicorn.Config(application, host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()

    from aiswap.service.servicectl import RUN_NAME  # noqa: PLC0415

    def on_quit(icon: Any, item: Any) -> None:  # noqa: ARG001
        server.should_exit = True
        icon.stop()

    menu = pystray.Menu(
        pystray.MenuItem(f"aiswap — http://127.0.0.1:{port} (running)", None, enabled=False),
        pystray.MenuItem("Open dashboard", lambda *_: __import__("webbrowser").open(f"http://127.0.0.1:{port}")),
        pystray.MenuItem("Quit", on_quit),
    )
    icon = pystray.Icon(RUN_NAME, menu=menu, title=f"aiswap :{port}")
    icon.run()
