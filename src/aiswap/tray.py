"""System tray icon with embedded gateway (Windows-first, research R7)."""

from __future__ import annotations

import asyncio
import socket
import threading
import webbrowser
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from aiswap import db as aiswap_db
from aiswap.config import Settings
from aiswap.proxy.app import create_app
from aiswap.proxy.context import AppState, ensure_token


def tray_image() -> Image.Image:
    """Two opposing arrows (swap); pystray shows no icon at all without an image."""
    image = Image.new("RGBA", (64, 64), (13, 17, 23, 255))
    draw = ImageDraw.Draw(image)
    green = (63, 185, 80, 255)
    draw.line([(12, 22), (42, 22)], fill=green, width=7)
    draw.polygon([(40, 10), (56, 22), (40, 34)], fill=green)
    draw.line([(22, 43), (52, 43)], fill=green, width=7)
    draw.polygon([(24, 31), (8, 43), (24, 55)], fill=green)
    return image


def run_tray() -> None:
    import pystray

    session_factory = aiswap_db.get_sessionmaker()

    async def _prepare() -> tuple[AppState, int]:
        await aiswap_db.init_db(aiswap_db.get_engine())
        await ensure_token(session_factory)
        async with session_factory() as session:
            settings = await Settings.load(session)
        state = AppState(session_factory, settings, static_dir=Path(__file__).parent / "static")
        return state, settings.port

    state, port = asyncio.run(_prepare())
    url = f"http://127.0.0.1:{port}"
    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", port)) == 0:
            print(f"port {port} is already in use; opening {url} instead of starting a second gateway")  # noqa: T201
            webbrowser.open(url)
            return
    application = create_app(state, scan_on_start=True, enable_jobs=True)

    import uvicorn

    server = uvicorn.Server(uvicorn.Config(application, host="127.0.0.1", port=port, log_level="error"))
    gateway = threading.Thread(target=server.run, daemon=True)
    gateway.start()

    from aiswap.service.servicectl import RUN_NAME  # noqa: PLC0415

    def on_quit(icon: Any, item: Any) -> None:  # noqa: ARG001
        server.should_exit = True
        icon.stop()

    menu = pystray.Menu(
        pystray.MenuItem(f"aiswap — http://127.0.0.1:{port} (running)", None, enabled=False),
        pystray.MenuItem("Open dashboard", lambda *_: webbrowser.open(url)),
        pystray.MenuItem("Quit", on_quit),
    )
    icon = pystray.Icon(RUN_NAME, icon=tray_image(), menu=menu, title=f"aiswap :{port}")
    icon.run()
    gateway.join(timeout=10)  # let shutdown close Claude plan processes
