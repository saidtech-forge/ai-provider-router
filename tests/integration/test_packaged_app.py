"""What the installed exe relies on: a stored proxy token, a clean purge, window-free autostart."""

from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import sys

import pytest
from typer.testing import CliRunner

from aiswap import __main__, cli, secrets, tray
from aiswap import db as aiswap_db
from aiswap.config import Settings
from aiswap.proxy.context import ensure_token, hash_token
from aiswap.service import servicectl


@pytest.fixture()
def database(tmp_path, monkeypatch):
    engine = aiswap_db.create_db(tmp_path / "app.db")
    sm = aiswap_db.make_sessionmaker(engine)

    async def _init() -> None:
        await aiswap_db.init_db(engine)
        await engine.dispose()

    asyncio.run(_init())
    monkeypatch.setattr(aiswap_db, "get_engine", lambda: engine)
    monkeypatch.setattr(aiswap_db, "get_sessionmaker", lambda: sm)
    secrets.delete_proxy_token()
    yield sm
    secrets.delete_proxy_token()


def stored_hash(sm) -> str:
    async def _load() -> str:
        async with sm() as session:
            return (await Settings.load(session)).proxy_token_hash

    return asyncio.run(_load())


def test_init_keeps_the_token_in_the_credential_store(database, monkeypatch):
    monkeypatch.setattr("aiswap.discovery.scan", lambda: type("Empty", (), {"candidates": [], "notes": []})())

    async def _no_check(*_args) -> None:
        return None

    monkeypatch.setattr(cli, "_report_verification", _no_check)
    result = CliRunner().invoke(cli.app, ["init"], input="en\nfirst\nopenai\nsk-test\n\n")
    assert result.exit_code == 0, (result.output, result.exception)

    token = secrets.get_proxy_token()
    assert token and hash_token(token) == stored_hash(database)
    assert token in result.output


def test_a_token_is_created_once(database):
    first = asyncio.run(ensure_token(database))
    assert first and secrets.get_proxy_token() == first
    assert asyncio.run(ensure_token(database)) is None
    assert secrets.get_proxy_token() == first


def test_purge_removes_the_proxy_token_so_the_next_start_makes_a_new_one(database, monkeypatch):
    monkeypatch.setattr(servicectl, "RUN_NAME", "aiswap-test-run")
    old = asyncio.run(ensure_token(database))

    servicectl.uninstall(purge_keys=True)

    assert secrets.get_proxy_token() is None
    assert stored_hash(database) == ""
    new = asyncio.run(ensure_token(database))
    assert new and new != old


def test_autostart_of_the_exe_uses_the_windowless_program(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "aiswap.exe"))
    assert servicectl.autostart_command() == f'"{tmp_path / "aiswapw.exe"}" tray'


def test_autostart_from_python_avoids_a_console_window(tmp_path, monkeypatch):
    (tmp_path / "pythonw.exe").touch()
    monkeypatch.setattr(sys, "executable", str(tmp_path / "python.exe"))
    assert servicectl.autostart_command() == f'"{tmp_path / "pythonw.exe"}" -m aiswap tray'


def test_without_a_console_output_goes_to_a_log_file(tmp_path, monkeypatch):
    monkeypatch.setattr(__main__, "user_log_dir", lambda *_args, **_kwargs: str(tmp_path))
    monkeypatch.setattr(sys, "stdout", None)
    monkeypatch.setattr(sys, "stderr", None)

    __main__.ensure_streams()
    print("started")  # noqa: T201
    log = sys.stdout
    assert sys.stderr is log
    log.close()

    assert "started" in (tmp_path / "gateway.log").read_text(encoding="utf-8")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows tray")
def test_a_second_tray_opens_the_dashboard_instead_of_a_dead_gateway(database, monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr("webbrowser.open", opened.append)

    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        port = busy.getsockname()[1]

        async def _load(_session) -> Settings:
            return Settings(port=port)

        monkeypatch.setattr(Settings, "load", _load)
        tray.run_tray()

    assert opened == [f"http://127.0.0.1:{port}"]


def test_commands_work_on_a_machine_that_never_ran_init(tmp_path):
    env = {**os.environ, "AISWAP_DB": str(tmp_path / "fresh.db")}
    result = subprocess.run(  # noqa: S603 - this interpreter, fixed arguments
        [sys.executable, "-m", "aiswap", "accounts", "list"], env=env, capture_output=True, timeout=180, check=False
    )
    assert result.returncode == 0, result.stderr.decode(errors="replace")[-2000:]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows installer")
def test_the_running_exe_is_visible_to_the_installer(monkeypatch):
    import ctypes

    monkeypatch.setattr(__main__, "INSTALL_MUTEX", "aiswap-test-app")
    __main__.hold_install_mutex()
    synchronize = 0x00100000
    assert ctypes.windll.kernel32.OpenMutexW(synchronize, False, "aiswap-test-app")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows tray")
def test_the_tray_shows_an_icon_and_runs_the_same_gateway_as_serve(database, monkeypatch):
    import pystray
    import uvicorn

    built: dict = {}
    monkeypatch.setattr(tray, "create_app", lambda _state, **kwargs: built.update(kwargs))
    monkeypatch.setattr(uvicorn.Server, "run", lambda _self: None)
    monkeypatch.setattr(pystray.Icon, "run", lambda self, setup=None: built.update(image=self.icon))
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]

    async def _load(_session) -> Settings:
        return Settings(port=port)

    monkeypatch.setattr(Settings, "load", _load)
    tray.run_tray()

    assert built["scan_on_start"] and built["enable_jobs"]
    assert built["image"] is not None


def test_the_ci_keyring_fallback_loads():
    env = {**os.environ, "AISWAP_KEYRING_BACKEND": "alt"}
    code = "import aiswap.secrets, keyring; print(type(keyring.get_keyring()).__name__)"
    result = subprocess.run(  # noqa: S603 - this interpreter, fixed arguments
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=180, check=False
    )
    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.strip() == "PlaintextKeyring"


async def test_the_port_answers_before_the_first_catalog_refresh(engine, monkeypatch):
    import asyncio
    import time

    import httpx

    from aiswap.proxy.app import create_app
    from aiswap.proxy.context import AppState
    from aiswap.service import jobs

    gate = asyncio.Event()

    async def slow_refresh(_session_factory) -> None:
        await gate.wait()

    monkeypatch.setattr(jobs, "refresh_catalog_job", slow_refresh)
    state = AppState(aiswap_db.make_sessionmaker(engine), Settings(), static_dir=None)
    app = create_app(state, enable_jobs=True)

    started = time.monotonic()
    async with app.router.lifespan_context(app):
        assert time.monotonic() - started < 5
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8787") as client:
            assert (await client.get("/healthz", timeout=5)).status_code == 200
        gate.set()


@pytest.mark.parametrize(
    ("platform", "target", "expected"),
    [
        ("darwin", "Library/LaunchAgents/com.aiswap.gateway.plist", "<key>RunAtLoad</key><true/>"),
        ("linux", ".config/systemd/user/aiswap.service", "ExecStart="),
    ],
)
def test_autostart_on_macos_and_linux(tmp_path, monkeypatch, platform, target, expected, capsys):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(servicectl.Path, "home", lambda: home)
    monkeypatch.setattr(servicectl.sys, "platform", platform)
    from pathlib import Path as Program

    monkeypatch.setattr(servicectl, "autostart_program", lambda: (Program("/opt/aiswap"), ["tray"]))
    ran: list[tuple[str, ...]] = []
    monkeypatch.setattr(
        servicectl,
        "_run",
        lambda *command: ran.append(command) or "",
    )

    assert "registered autostart" in servicectl.install()
    file = home / target
    assert expected in file.read_text(encoding="utf-8")

    assert "autostart removed" in servicectl.uninstall()
    assert not file.exists()
    assert ran  # enable and disable were attempted


async def test_a_paused_gateway_refuses_work_in_both_protocol_shapes(app_client, session, mock_server):
    from dataclasses import replace

    from tests.conftest import seed_account

    client, sm = app_client
    await seed_account(session, mock_server, "acc", "key-ok", 1, group=None)
    await session.commit()
    await client.post("/api/catalog/refresh")
    gateway = client._transport.app.state.gateway  # noqa: SLF001 - the app under test
    gateway.settings = replace(gateway.settings, paused=True)

    paused = await client.post("/v1/chat/completions", json={"model": "mock-ok", "messages": []})
    assert paused.status_code == 503 and "paused" in paused.text
    anthropic = await client.post("/v1/messages", json={"model": "mock-ok", "max_tokens": 5, "messages": []})
    assert anthropic.status_code == 503 and "paused" in anthropic.text


def test_the_tray_pause_switch_persists_and_reloads(database):
    from aiswap import tray
    from aiswap.config import Settings

    class State:
        session_factory = database

    state = State()
    state.settings = Settings()
    tray.set_paused(state, True)
    assert state.settings.paused is True
    async def loaded() -> bool:
        async with database() as session:
            return (await Settings.load(session)).paused
    assert asyncio.run(loaded()) is True
    tray.set_paused(state, False)
    assert state.settings.paused is False


async def test_status_reports_the_paused_switch(app_client):
    from dataclasses import replace

    client, _sm = app_client
    gateway = client._transport.app.state.gateway  # noqa: SLF001 - the app under test

    assert (await client.get("/api/status")).json()["paused"] is False
    gateway.settings = replace(gateway.settings, paused=True)
    assert (await client.get("/api/status")).json()["paused"] is True
