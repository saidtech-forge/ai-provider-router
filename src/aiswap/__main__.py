import sys
from pathlib import Path

from platformdirs import user_log_dir

LOG_LIMIT = 5 * 1024 * 1024
INSTALL_MUTEX = "aiswap-app"  # AppMutex in packaging/aiswap.iss


def ensure_streams() -> None:
    """pythonw and the windowless exe have no stdout/stderr; logging fails on None, so write to a file."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    log = Path(user_log_dir("aiswap", appauthor=False)) / "gateway.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    mode = "w" if log.exists() and log.stat().st_size > LOG_LIMIT else "a"
    stream = log.open(mode, encoding="utf-8", buffering=1)
    sys.stdout = sys.stdout or stream
    sys.stderr = sys.stderr or stream


def hold_install_mutex() -> None:
    """Lets the installer and uninstaller see that the exe is running; Windows frees it on exit."""
    if sys.platform == "win32":
        import ctypes  # noqa: PLC0415

        ctypes.windll.kernel32.CreateMutexW(None, False, INSTALL_MUTEX)


def run() -> None:
    ensure_streams()
    if getattr(sys, "frozen", False):
        hold_install_mutex()
    if sys.argv[1:2] == ["update"]:
        from aiswap import update  # noqa: PLC0415 - must run without the engine loaded

        raise SystemExit(update.main(sys.argv[2:]))
    from aiswap.cli import main  # noqa: PLC0415 - rich and uvicorn bind the streams at import

    main()


if __name__ == "__main__":
    run()
