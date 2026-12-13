"""Drive a built aiswap against the mock provider. Isolated: temp DB, test keyring, spare port.

usage: uv run python packaging/smoke.py <folder holding aiswap.exe> [port]
"""

import os
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["AISWAP_KEYRING_SERVICE"] = "aiswap-test"

import httpx  # noqa: E402
from tests.mock_provider import MockProvider  # noqa: E402

from aiswap import secrets  # noqa: E402

folder = Path(sys.argv[1])
port = int(sys.argv[2]) if len(sys.argv) > 2 else 8791
work = Path(tempfile.mkdtemp(prefix="aiswap-smoke-"))
KEEP = ("PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "COMSPEC", "PATHEXT", "USERPROFILE", "APPDATA",
        "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE", "USERNAME", "USERDOMAIN", "HOMEDRIVE", "HOMEPATH", "PSMODULEPATH")
env = {key: value for key, value in os.environ.items() if key.upper() in KEEP}
# The programs below are fixed paths inside the build; the environment carries no arguments.  # nosemgrep
env |= {
    "AISWAP_DB": str(work / "smoke.db"),
    "WIN_PD_OVERRIDE_LOCAL_APPDATA": str(work / "local"),
}
for key in ("AISWAP_KEYRING_SERVICE", "AISWAP_KEYRING_BACKEND"):  # test isolation knobs, not secrets
    if os.environ.get(key):
        env[key] = os.environ[key]

with socket.socket() as probe:
    assert probe.connect_ex(("127.0.0.1", port)) != 0, f"port {port} busy"

secrets.delete_proxy_token()
mock = MockProvider()
mock_url = mock.start()
results: dict[str, bool] = {}


def cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603 - fixed exe path inside the build, no untrusted input
        # nosemgrep: dangerous-subprocess-use-tainted-env-args
        [str(folder / "aiswap.exe"), *args], env=env, capture_output=True, text=True,
        encoding="utf-8", timeout=180
    )


def serve_and(program: str, checks: Callable[[], None]) -> None:
    process = subprocess.Popen(  # noqa: S603 - fixed exe path inside the build, no untrusted input
        # nosemgrep: dangerous-subprocess-use-tainted-env-args
        [str(folder / program), "serve", "--port", str(port), "--no-jobs"], env=env,
        stdout=subprocess.DEVNULL if program == "aiswap.exe" else None,
    )
    try:
        started = time.time()
        while True:
            try:
                httpx.get(f"http://127.0.0.1:{port}/", timeout=2)
                break
            except httpx.HTTPError:
                assert process.poll() is None, f"{program} exited with {process.returncode}"
                assert time.time() - started < 120, f"{program} did not answer"
                time.sleep(0.5)
        print(f"{program} answering after {time.time() - started:.1f}s")
        checks()
    finally:
        process.terminate()
        process.wait(timeout=30)


def full_checks() -> None:
    base = f"http://127.0.0.1:{port}"
    token = secrets.get_proxy_token()
    auth = {"Authorization": f"Bearer {token}"}
    page = httpx.get(base + "/", timeout=30)
    token_in_page = (
        page.text.split("__AISWAP_TOKEN__=")[-1].split("</script>")[0].strip()
        if "__AISWAP_TOKEN__" in page.text else ""
    )
    results["dashboard served"] = page.status_code == 200 and token_in_page == f'"{token}"'
    asset = page.text.split('src="')[1].split('"')[0] if 'src="' in page.text else ""
    results["dashboard script served"] = bool(asset) and httpx.get(base + asset, timeout=30).status_code == 200
    results["management API"] = httpx.get(base + "/api/accounts", headers=auth, timeout=60).status_code == 200
    message = [{"role": "user", "content": "hi"}]
    for name, path, body in (
        ("openai chat", "/v1/chat/completions", {"model": "mock-ok", "messages": message}),
        ("openai stream", "/v1/chat/completions", {"model": "mock-ok", "messages": message, "stream": True}),
        ("anthropic messages", "/v1/messages", {"model": "mock-ok", "messages": message, "max_tokens": 50}),
        ("anthropic stream", "/v1/messages",
         {"model": "mock-ok", "messages": message, "max_tokens": 50, "stream": True}),
    ):
        reply = httpx.post(base + path, headers=auth, json=body, timeout=120)
        ok = reply.status_code == 200 and "aiswap:" not in reply.text
        results[name] = ok
        if not ok:
            print(name, reply.status_code, reply.text[:600])


try:
    added = cli("accounts", "add", "--provider", "openai", "--label", "smoke", "--api-key", "key-ok",
                "--base-url", mock_url)
    results["cli account add"] = added.returncode == 0
    print(added.stdout, added.stderr[-1500:])
    pooled = cli("pools", "set", "mock-ok", "--order", "smoke")
    results["cli pool set"] = pooled.returncode == 0
    if pooled.returncode:
        print(pooled.stdout, pooled.stderr[-1500:])
    serve_and("aiswap.exe", full_checks)
    serve_and("aiswapw.exe", lambda: results.__setitem__("windowless serve", True))
    results["windowless log file"] = any((work / "local").rglob("gateway.log"))
finally:
    cli("accounts", "remove", "1", "--no-confirm")
    secrets.delete_proxy_token()
    mock.stop()

for name, ok in results.items():
    print(f"{'PASS' if ok else 'FAIL'}  {name}")
sys.exit(0 if all(results.values()) else 1)

