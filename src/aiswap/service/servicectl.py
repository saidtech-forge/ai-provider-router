"""Autostart management (research R7): Windows HKCU Run key; other OSes honestly deferred."""

from __future__ import annotations

import sys
from pathlib import Path

from aiswap import db as aiswap_db
from aiswap import secrets
from aiswap.config import set_setting

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_NAME = "aiswap"


def autostart_command() -> str:
    """The windowless program that runs the tray: the packaged exe, or pythonw for a Python install."""
    program = Path(sys.executable)
    if getattr(sys, "frozen", False):
        return f'"{program.with_name("aiswapw.exe")}" tray'
    windowless = program.with_name("pythonw.exe")
    return f'"{windowless if windowless.exists() else program}" -m aiswap tray'


def install() -> str:
    if sys.platform != "win32":
        return "autostart: not yet supported on this OS (Windows-first release; launchd/systemd planned)"
    import winreg  # noqa: PLC0415

    command = autostart_command()
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, RUN_NAME, 0, winreg.REG_SZ, command)
    return f"registered autostart: {command}"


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
    else:
        messages.append("autostart: not supported on this OS")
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
