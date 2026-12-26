"""Autostart management (research R7, AC-27): a user-session entry on each desktop OS.

Windows: an HKCU Run value. macOS: a LaunchAgent. Linux: a systemd user unit. Never a system
service: the credential store is per user (D12).
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from aiswap import db as aiswap_db
from aiswap import secrets
from aiswap.config import set_setting

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "aiswap"
MAC_LABEL = "com.aiswap.gateway"
LINUX_UNIT = "aiswap.service"


def autostart_program() -> tuple[Path, list[str]]:
    """(program, arguments after it) that run the tray without a window."""
    program = Path(sys.executable)
    if getattr(sys, "frozen", False):
        windowless = program.with_name("aiswapw.exe") if sys.platform == "win32" else program
        return windowless, ["tray"]
    if sys.platform == "win32":
        windowless = program.with_name("pythonw.exe")
        return (windowless if windowless.exists() else program), ["-m", "aiswap", "tray"]
    return program, ["-m", "aiswap", "tray"]


def autostart_command() -> str:
    """The Windows Run value: one command line with a quoted program."""
    program, args = autostart_program()
    return " ".join([f'"{program}"', *args])


def _mac_plist() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{MAC_LABEL}.plist"


def _plist_text() -> str:
    program, args = autostart_program()
    arguments = "".join(f"    <string>{part}</string>\n" for part in [str(program), *args])
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0">\n<dict>\n'
        f"  <key>Label</key><string>{MAC_LABEL}</string>\n"
        "  <key>ProgramArguments</key>\n  <array>\n"
        f"{arguments}"
        "  </array>\n"
        "  <key>RunAtLoad</key><true/>\n"
        "</dict>\n</plist>\n"
    )


def _linux_unit() -> Path:
    base = Path.home() / ".config" / "systemd" / "user"
    return base / LINUX_UNIT


def _unit_text() -> str:
    program, args = autostart_program()
    return (
        "[Unit]\nDescription=aiswap - local AI provider swap gateway\n\n"
        "[Service]\nType=simple\n"
        f'ExecStart="{program}" {" ".join(args)}\n'
        "Restart=on-failure\n\n"
        "[Install]\nWantedBy=default.target\n"
    )


def _uid() -> int:
    """The login user for launchctl; 0 off macOS, where launchctl is never called for real."""
    return os.getuid() if hasattr(os, "getuid") else 0


def _run(*command: str) -> str:
    """Run an enable/disable command; its own failure must not hide what was written."""
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=20, check=False)  # noqa: S603
    except (OSError, subprocess.TimeoutExpired) as error:
        return f" ({command[0]} could not run: {error})"
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()
        return f" ({command[0]} said: {detail[-1] if detail else result.returncode})"
    return ""


def install() -> str:
    program, args = autostart_program()
    if sys.platform == "win32":
        import winreg  # noqa: PLC0415

        command = autostart_command()
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, command)
        return f"registered autostart: {command}"
    if sys.platform == "darwin":
        target = _mac_plist()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(_plist_text(), encoding="utf-8")
        note = _run("launchctl", "bootstrap", f"gui/{_uid()}", str(target))
        return f"registered autostart: {target} (LaunchAgent, runs at login){note}"
    target = _linux_unit()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(_unit_text(), encoding="utf-8")
    note = _run("systemctl", "--user", "daemon-reload") + _run(
        "systemctl", "--user", "enable", LINUX_UNIT
    )
    return f"registered autostart: {target} (systemd user unit, runs at login){note}"


def uninstall(purge_keys: bool = False) -> str:
    messages = []
    if sys.platform == "win32":
        import winreg  # noqa: PLC0415

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, RUN_NAME)
            messages.append("autostart removed")
        except FileNotFoundError:
            messages.append("autostart entry not found")
    elif sys.platform == "darwin":
        target = _mac_plist()
        if target.exists():
            removed = _run("launchctl", "bootout", f"gui/{_uid()}", str(target))
            messages.append("autostart removed" + removed)
            target.unlink(missing_ok=True)
        else:
            messages.append("autostart entry not found")
    else:
        target = _linux_unit()
        if target.exists():
            messages.append("autostart removed" + _run("systemctl", "--user", "disable", LINUX_UNIT))
            target.unlink(missing_ok=True)
        else:
            messages.append("autostart entry not found")
    if purge_keys:
        import asyncio  # noqa: PLC0415

        async def _purge() -> int:
            await aiswap_db.init_db(aiswap_db.get_engine())
            sm = aiswap_db.get_sessionmaker()
            async with sm() as session:
                from sqlalchemy import select  # noqa: PLC0415

                from aiswap.models import Account  # noqa: PLC0415

                accounts = (await session.execute(select(Account))).scalars().all()
                for account in accounts:
                    secrets.delete_account_secrets(account.secret_refs)
                secrets.delete_proxy_token()
                await set_setting(session, "proxy_token_hash", "")
                await session.commit()
                return len(accounts)

        count = asyncio.run(_purge())
        messages.append(f"purged the proxy token and the credentials of {count} accounts")
    return "; ".join(messages)
