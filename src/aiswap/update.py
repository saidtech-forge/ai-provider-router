"""`aiswap update` (FR-020): upgrade the provider-adapter engine, LiteLLM.

Standard library and platformdirs only. LiteLLM ships a compiled module, and Windows refuses to
replace it while a process has it loaded, which leaves the package half removed. So this path must
never import the gateway.
"""

from __future__ import annotations

import argparse
import contextlib
import http.client
import json
import os
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
from importlib.metadata import version
from pathlib import Path

from platformdirs import user_data_dir

NOTES_URL = "https://github.com/BerriAI/litellm/releases"
PROVIDERS_CODE = "import json, litellm; print(json.dumps([getattr(p, 'value', p) for p in litellm.provider_list]))"
UV_TIMEOUT_S = 600


def engine_unlocked() -> bool:
    """Windows refuses to replace a loaded compiled module; renaming one proves it is free."""
    import litellm  # noqa: PLC0415 - the installed package, not the module in use

    native = sorted(Path(litellm.__file__).parent.rglob("*.pyd"))
    for file in native:
        aside = file.with_name(file.name + ".aiswap-check")
        try:
            file.rename(aside)
            aside.rename(file)
        except OSError:
            return False
    return True


def installed_version() -> str:
    return version("litellm")


def latest_version() -> str:
    """pypi.org over HTTPS, host and path fixed: no scheme or URL is ever taken from input."""
    connection = http.client.HTTPSConnection("pypi.org", timeout=30)
    try:
        connection.request("GET", "/pypi/litellm/json", headers={"Accept": "application/json"})
        response = connection.getresponse()
        body = response.read()
    finally:
        connection.close()
    return json.loads(body)["info"]["version"]


def release(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", text)[:3])


def install_mode() -> str:
    if getattr(sys, "frozen", False):
        return "packaged"
    return "checkout" if (Path(__file__).parents[2] / "uv.lock").exists() else "installed"


def gateway_port() -> int:
    database = Path(os.environ.get("AISWAP_DB") or Path(user_data_dir("aiswap", appauthor=False)) / "aiswap.db")
    if database.exists():
        with contextlib.suppress(sqlite3.Error), contextlib.closing(
            sqlite3.connect(f"{database.resolve().as_uri()}?mode=ro", uri=True)
        ) as connection:
            row = connection.execute("SELECT value FROM settings WHERE key = 'port'").fetchone()
            if row:
                return int(json.loads(row[0]))
    return 8787


def gateway_running(port: int) -> bool:
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", port)) == 0


def providers() -> set[str]:
    """Providers of the engine as installed now; a fresh process, so it also proves the import works."""
    result = subprocess.run(  # noqa: S603 - this interpreter, fixed code
        [sys.executable, "-c", PROVIDERS_CODE], capture_output=True, text=True, timeout=300, check=True
    )
    return set(json.loads(result.stdout.strip().splitlines()[-1]))


def uv_install(uv: str, target: str, *extra: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - resolved uv, version from PyPI or the installed metadata
        [uv, "pip", "install", "--python", sys.executable, *extra, f"litellm=={target}"],
        capture_output=True,
        text=True,
        check=False,
        timeout=UV_TIMEOUT_S,
    )


def upgrade(uv: str, current: str, latest: str) -> int:
    try:
        before = providers()
    except (subprocess.SubprocessError, ValueError) as error:
        print(f"the installed engine cannot even be imported, so it is not upgraded here: {error}")
        return 1
    result = uv_install(uv, latest)
    try:
        if result.returncode != 0:
            raise RuntimeError(result.stderr.strip())
        after = providers()
    except (RuntimeError, subprocess.SubprocessError) as error:
        print(f"upgrade failed: {str(error)[-1500:]}")
        restored = uv_install(uv, current, "--reinstall-package", "litellm")  # forces the old files back
        if restored.returncode == 0:
            print(f"restored LiteLLM {current}")
        else:
            print(f"restoring failed too; reinstall aiswap. {restored.stderr.strip()[-800:]}")
        return 1
    added = sorted(after - before)
    print(f"upgraded LiteLLM {current} -> {latest}")
    print(f"newly supported providers: {', '.join(added) if added else 'none'}")
    if removed := sorted(before - after):
        print(f"providers no longer supported: {', '.join(removed)}")
    print("aiswap's accounts, keys and settings are unchanged. Start the gateway again to use the new engine.")
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="aiswap update", description="Upgrade the provider engine (LiteLLM).")
    parser.add_argument("--check", action="store_true", help="only report, change nothing")
    parser.add_argument("--yes", action="store_true", help="do not ask before upgrading")
    options = parser.parse_args(argv)

    current = installed_version()
    try:
        latest = latest_version()
    except (OSError, ValueError, KeyError) as error:
        print(f"could not check for a newer engine: {error}")
        return 1
    if release(latest) <= release(current):
        print(f"LiteLLM {current} is up to date")
        return 0
    print(f"LiteLLM {current} installed, {latest} available. Release notes: {NOTES_URL}")
    if release(latest)[:2] != release(current)[:2]:
        print("This is more than a patch release: read the notes for breaking changes first.")
    if options.check:
        return 0

    mode = install_mode()
    if mode == "packaged":
        print("The packaged app carries its own engine; install a newer aiswap setup file to update it.")
        return 0
    if mode == "checkout":
        print("This runs from a source checkout. Upgrade it there: uv lock --upgrade-package litellm; uv sync")
        return 0
    if "litellm" in sys.modules:
        print("Run `aiswap update` from a terminal: the engine cannot be replaced while it is loaded.")
        return 1
    uv = shutil.which("uv")
    if uv is None:
        print(f'uv is not on PATH. Quit aiswap, then: "{sys.executable}" -m pip install litellm=={latest}')
        return 1
    if gateway_running(port := gateway_port()):
        print(f"The gateway is running on port {port}. Quit it (tray > Quit, or Ctrl+C), then run this again.")
        return 1
    if not engine_unlocked():
        print("Another program still has the engine loaded (a gateway on another port? a Python shell?).")
        print("Quit it, then run this again: replacing the files now would leave the engine broken.")
        return 1
    plan = uv_install(uv, latest, "--dry-run")
    print(plan.stderr.strip())
    if plan.returncode != 0:
        return 1
    if not options.yes:
        try:
            answer = input("Upgrade now? [y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() != "y":
            print("nothing changed")
            return 0
    return upgrade(uv, current, latest)
