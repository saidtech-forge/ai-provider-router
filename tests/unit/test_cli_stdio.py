"""The CLI under redirected output: Windows writes pipes in the ANSI code page, which the CLI's arrows
and Arabic cannot pass. Importing the CLI must make its pipes UTF-8 first."""

from __future__ import annotations

import os
import subprocess
import sys

CODE = (
    "import sys; import aiswap.cli as cli; "
    "cli.console.print('configured -> ok  \\u2192  \\u2713  \\u0627\\u0644\\u0639\\u0631\\u0628\\u064a\\u0629'); "
    "print(sys.stdout.encoding, sys.stderr.encoding)"
)


def test_piped_output_is_utf8_and_never_crashes_on_arrows_or_arabic():
    done = subprocess.run(  # noqa: S603 — the project's interpreter with a constant script
        [sys.executable, "-c", CODE],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "cp1252", "PYTHONUTF8": "0"},
        timeout=120,
    )

    assert done.returncode == 0, done.stderr
    assert "→  ✓  العربية" in done.stdout
    assert done.stdout.rstrip().endswith("utf-8 utf-8")


def test_an_already_utf8_stream_is_left_alone():
    done = subprocess.run(  # noqa: S603 — the project's interpreter with a constant script
        [sys.executable, "-c", CODE],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
        timeout=120,
    )

    assert done.returncode == 0 and "→" in done.stdout
