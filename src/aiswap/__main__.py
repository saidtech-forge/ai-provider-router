import sys
from pathlib import Path

from platformdirs import user_log_dir

LOG_LIMIT = 5 * 1024 * 1024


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


def run() -> None:
    ensure_streams()
    from aiswap.cli import main  # noqa: PLC0415 - rich and uvicorn bind the streams at import

    main()


if __name__ == "__main__":
    run()
