"""Kept for links from older versions: the ChatGPT sign-in now finishes in the dashboard."""

from __future__ import annotations

from html import escape
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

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
async def chatgpt_callback(request: Request) -> Any:
    if (request.headers.get("host") or "").split(":")[0] not in LOCAL_HOSTS:
        return HTMLResponse("loopback only", status_code=403)
    return _page(False, "This sign-in finishes in the dashboard; start it there and enter the code it shows.")
