"""Browser redirect target for the ChatGPT sign-in.

OpenAI sends the owner's browser back to http://127.0.0.1:<port>/auth/callback, which carries no
proxy token, so this route is not behind the guard. It is safe because the one-time `state` value
issued by the gateway must match a pending attempt, and the Host header must be loopback.
"""

from __future__ import annotations

from html import escape
from typing import Any

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from aiswap import chatgpt
from aiswap.proxy.context import LOCAL_HOSTS

router = APIRouter()


def _page(ok: bool, message: str) -> HTMLResponse:
    title = "Connected" if ok else "Sign-in failed"
    arabic = "تم الربط. يمكنك إغلاق هذه الصفحة." if ok else "فشل تسجيل الدخول. أغلق الصفحة وحاول مجددًا."
    colour = "#39d98a" if ok else "#ff6b6b"
    body = (
        '<!doctype html><meta charset="utf-8"><title>aiswap</title>'
        '<body style="font-family:Consolas,monospace;background:#0b0f14;color:#d6e2f0;padding:48px;max-width:640px">'
        f'<h2 style="color:{colour}">{escape(title)}</h2><p>{escape(message)}</p>'
        f'<p dir="rtl">{escape(arabic)}</p></body>'
    )
    return HTMLResponse(body, status_code=200 if ok else 400, headers={"Cache-Control": "no-store"})


@router.get("/auth/callback", response_class=HTMLResponse, include_in_schema=False)
async def chatgpt_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    client_id: str | None = None,
) -> Any:
    if (request.headers.get("host") or "").split(":")[0] not in LOCAL_HOSTS:
        return HTMLResponse("loopback only", status_code=403)
    attempt = chatgpt.attempt_for_state(state or "")
    if attempt is None:
        return _page(False, "This sign-in is unknown or has expired. Start it again from the dashboard.")
    if error:
        attempt.status = "error"
        attempt.detail = "ChatGPT plan usage was not allowed" if error == "access_denied" else error
        return _page(False, attempt.detail)
    if not code:
        attempt.status, attempt.detail = "error", "OpenAI returned no sign-in code"
        return _page(False, attempt.detail)
    try:
        await chatgpt.complete_login(request.app.state.gateway.session_factory, attempt, code, client_id)
    except chatgpt.LoginError as exc:
        attempt.status, attempt.detail = "error", str(exc)
        return _page(False, attempt.detail)
    except httpx.HTTPError:
        attempt.status, attempt.detail = "error", "Could not reach OpenAI to finish the sign-in"
        return _page(False, attempt.detail)
    return _page(True, f"{attempt.label} can now use your ChatGPT plan.")
