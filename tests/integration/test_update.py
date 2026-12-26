"""`aiswap update`: never replaces a loaded or running engine, and restores it when an upgrade fails."""

from __future__ import annotations

import socket
import subprocess
import sys

import pytest

from aiswap import update


@pytest.fixture()
def newer(monkeypatch, tmp_path):
    """An installed (not checkout, not packaged) aiswap with a newer engine available and uv on PATH."""
    monkeypatch.setenv("AISWAP_DB", str(tmp_path / "none.db"))
    monkeypatch.setattr(update, "installed_version", lambda: "1.0.0")
    monkeypatch.setattr(update, "latest_version", lambda: "1.2.0")
    monkeypatch.setattr(update, "install_mode", lambda: "installed")
    monkeypatch.setattr(update.shutil, "which", lambda _name: "uv")
    monkeypatch.setattr(update, "gateway_running", lambda _port: False)
    monkeypatch.delitem(sys.modules, "litellm", raising=False)
    calls: list[tuple[str, tuple[str, ...]]] = []
    outcome = {"1.2.0": 0, "1.0.0": 0}

    def fake_install(_uv: str, target: str, *extra: str) -> subprocess.CompletedProcess[str]:
        calls.append((target, extra))
        code = 0 if "--dry-run" in extra else outcome[target]
        return subprocess.CompletedProcess([], code, "", "boom" if code else "")

    monkeypatch.setattr(update, "uv_install", fake_install)
    seen = iter([{"openai"}, {"openai", "newco"}])
    monkeypatch.setattr(update, "providers", lambda: next(seen))
    return calls, outcome


def applied(calls) -> list[str]:
    return [target for target, extra in calls if "--dry-run" not in extra]


def test_upgrade_reports_new_providers(newer, capsys):
    calls, _ = newer
    assert update.main(["--yes"]) == 0
    assert applied(calls) == ["1.2.0"]
    out = capsys.readouterr().out
    assert "newly supported providers: newco" in out
    assert "breaking changes" in out


def test_a_failed_upgrade_restores_the_old_engine(newer, capsys):
    calls, outcome = newer
    outcome["1.2.0"] = 2
    assert update.main(["--yes"]) == 1
    assert applied(calls) == ["1.2.0", "1.0.0"]
    assert ("1.0.0", ("--reinstall-package", "litellm")) in calls  # the flag that forces the restore
    assert "restored LiteLLM 1.0.0" in capsys.readouterr().out


def test_nothing_changes_without_a_yes(newer, monkeypatch):
    calls, _ = newer
    monkeypatch.setattr("builtins.input", lambda _prompt: "")
    assert update.main([]) == 0
    assert update.main(["--check"]) == 0
    assert applied(calls) == []


def test_another_program_holding_the_engine_blocks_the_upgrade(newer, monkeypatch):
    calls, _ = newer
    monkeypatch.setattr(update, "engine_unlocked", lambda: False)
    assert update.main(["--yes"]) == 1
    assert calls == []


def test_a_running_gateway_blocks_the_upgrade(newer, monkeypatch):
    calls, _ = newer
    monkeypatch.setattr(update, "gateway_running", lambda _port: True)
    assert update.main(["--yes"]) == 1
    assert calls == []


def test_a_loaded_engine_is_never_replaced(newer, monkeypatch):
    calls, _ = newer
    monkeypatch.setitem(sys.modules, "litellm", object())
    assert update.main(["--yes"]) == 1
    assert calls == []


@pytest.mark.parametrize("mode", ["packaged", "checkout"])
def test_packaged_and_source_installs_are_only_told_how(newer, monkeypatch, mode):
    calls, _ = newer
    monkeypatch.setattr(update, "install_mode", lambda: mode)
    assert update.main(["--yes"]) == 0
    assert calls == []


def test_the_gateway_check_sees_a_listening_port():
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        assert update.gateway_running(busy.getsockname()[1])


def test_the_update_command_loads_neither_the_engine_nor_compiled_libraries():
    code = (
        "import sys, aiswap.__main__, aiswap.update; "
        "print([n for n, m in sys.modules.items() if 'site-packages' in str(getattr(m, '__file__', '') or '') "
        "and str(m.__file__).endswith(('.pyd', '.so'))], 'litellm' in sys.modules)"
    )
    result = subprocess.run(  # noqa: S603 - this interpreter, fixed code
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=180, check=True
    )
    assert result.stdout.strip() == "[] False"
