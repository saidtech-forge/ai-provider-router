"""System tray: the gateway plus the owner's quick controls (FR-017)."""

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


def _second(work: Any) -> Any:
    """One short database step, run from the tray thread."""

    async def _run() -> Any:
        return await work()

    return asyncio.run(_run())


def set_paused(state: AppState, paused: bool) -> None:
    """Flip the switch every protocol route reads; the gateway keeps listening while paused."""
    from aiswap.config import set_setting  # noqa: PLC0415

    async def _apply() -> Settings:
        async with state.session_factory() as session:
            await set_setting(session, "paused", paused)
            await session.commit()
            return await Settings.load(session)

    state.settings = _second(_apply)


def toggle_account(account_id: int) -> str:
    """Disable at once; enabling runs the same check the dashboard runs before it returns."""

    from aiswap.models import Account  # noqa: PLC0415

    async def _load() -> tuple[str, str, bool]:
        async with aiswap_db.get_sessionmaker()() as session:
            account = await session.get(Account, account_id)
            if account is None:
                return "", "", False
            enabling = account.state == "disabled"
            account.state = "unverified" if enabling else "disabled"
            account.disabled_reason = None if enabling else "disabled by owner"
            await session.commit()
            return account.label, account.state, enabling

    label, now_state, enabling = _second(_load)
    if enabling:
        from aiswap.api.management import verify_account_now  # noqa: PLC0415

        _second(verify_account_now(aiswap_db.get_sessionmaker(), account_id))
    return f"{label}: {now_state}"


def accounts_for_menu() -> list[tuple[int, str, str]]:
    from sqlalchemy import select  # noqa: PLC0415

    from aiswap.models import Account  # noqa: PLC0415

    async def _load() -> list[tuple[int, str, str]]:
        async with aiswap_db.get_sessionmaker()() as session:
            rows = (await session.execute(select(Account).order_by(Account.id))).scalars().all()
            return [(row.id, row.label, row.state) for row in rows]

    return _second(_load)


def update_line() -> str:
    """What `aiswap update --check` would say, without loading or replacing the engine."""
    from aiswap import update  # noqa: PLC0415

    try:
        current, latest = update.installed_version(), update.latest_version()
    except Exception:  # noqa: BLE001 - no network is not a crash
        return "update check: offline"
    if update.release(latest) <= update.release(current):
        return f"engine {current} is up to date"
    return f"engine {latest} available (installed {current})"


def build_menu(pystray: Any, state: AppState, url: str, on_quit: Any) -> Any:
    def section_action(icon: Any, _item: Any) -> None:  # noqa: ARG001
        icon.menu = build_menu(pystray, state, url, on_quit)

    def pause(icon: Any, _item: Any) -> None:
        set_paused(state, not state.settings.paused)
        icon.menu = build_menu(pystray, state, url, on_quit)

    def toggle(account_id: int) -> Any:
        def action(icon: Any, _item: Any) -> None:
            result = toggle_account(account_id)
            with __import__("contextlib").suppress(Exception):
                icon.notify(result, "aiswap")
            icon.menu = build_menu(pystray, state, url, on_quit)

        return action

    def check_updates(icon: Any, _item: Any) -> None:
        with __import__("contextlib").suppress(Exception):
            icon.notify(update_line(), "aiswap")

    accounts = [
        pystray.MenuItem(
            f"{label} ({state_now})",
            toggle(account_id),
            checked=(lambda _item, state_now=state_now: state_now != "disabled"),
        )
        for account_id, label, state_now in accounts_for_menu()
    ]
    status = "paused - requests are refused" if state.settings.paused else f"{url} (running)"
    return pystray.Menu(
        pystray.MenuItem(f"aiswap - {status}", None, enabled=False),
        pystray.MenuItem("Resume proxy" if state.settings.paused else "Pause proxy", pause),
        pystray.MenuItem("Open dashboard", lambda *_: webbrowser.open(url)),
        pystray.MenuItem(
            "Accounts",
            pystray.Menu(*accounts) if accounts else pystray.Menu(pystray.MenuItem("none yet", None, enabled=False)),
        ),
        pystray.MenuItem("Check for updates", check_updates),
        pystray.MenuItem("Quit", on_quit),
    )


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

    def on_quit(icon: Any, _item: Any) -> None:  # noqa: ARG001
        server.should_exit = True
        icon.stop()

    menu = build_menu(pystray, state, url, on_quit)
    icon = pystray.Icon(RUN_NAME, icon=tray_image(), menu=menu, title=f"aiswap :{port}")
    icon.run()
    gateway.join(timeout=10)  # let shutdown close Claude plan processes
