"""Provider-reported balances, where the provider exposes them with the ordinary key.

OpenRouter answers `/credits` (purchased and used), DeepSeek answers `/user/balance`,
and z.ai coding-plan keys answer the usage-quota monitor with their window limits.
Native Anthropic and OpenAI keys expose no balance to the inference key — for those the
provider's own billing refusal is the signal, and the limits view says so instead of
inventing a number. Cached per account for 5 minutes; never on the reply's hot path.
"""

from __future__ import annotations

import time
from typing import Any
from urllib.parse import urlparse

import httpx

TTL = 300
_CACHE: dict[int, tuple[float, dict[str, Any]]] = {}

_TIMEOUT = httpx.Timeout(connect=10, read=15, write=15, pool=15)


def _base(account: Any, default: str) -> str:
    return (account.base_url_override or default).rstrip("/")


async def _openrouter(account: Any, api_key: str, headers: dict[str, str]) -> dict[str, Any] | None:
    url = f"{_base(account, 'https://openrouter.ai/api/v1')}/credits"
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        response = await client.get(url, headers={"Authorization": f"Bearer {api_key}"})
    if response.status_code != 200:
        return None
    data = (response.json() or {}).get("data") or {}
    total, used = float(data.get("total_credits") or 0), float(data.get("total_usage") or 0)
    return {"remaining_usd": round(total - used, 4), "currency": "USD"}


async def _deepseek(account: Any, api_key: str, headers: dict[str, str]) -> dict[str, Any] | None:
    url = f"{_base(account, 'https://api.deepseek.com')}/user/balance"
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        response = await client.get(url, headers={"Authorization": f"Bearer {api_key}"})
    if response.status_code != 200:
        return None
    infos = (response.json() or {}).get("balance_infos") or []
    if not infos:
        return None
    return {"remaining_text": str(infos[0].get("total_balance") or ""), "currency": str(infos[0].get("currency") or "")}


async def _zai_coding(account: Any, api_key: str, headers: dict[str, str]) -> dict[str, Any] | None:
    url = "https://api.z.ai/api/monitor/usage/quota/limit"
    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        response = await client.get(url, headers={"Authorization": f"Bearer {api_key}"})
    if response.status_code != 200:
        return None
    limits = (response.json() or {}).get("limits") or []
    windows = []
    unit_names = {1: "daily", 3: "hourly", 5: "per-5-minutes", 6: "weekly"}
    for limit in limits:
        if not isinstance(limit, dict) or limit.get("limit") in (None, 0):
            continue
        used_pct = round(float(limit.get("usage") or 0) / float(limit["limit"]) * 100, 1)
        unit_value: int | str | None = limit.get("unit")
        unit = unit_names.get(unit_value, str(unit_value)) if isinstance(unit_value, int) else "unknown"
        name = f"{unit} {str(limit.get('type') or '').lower()}"
        windows.append(
            {"name": name, "used_pct": used_pct, "remaining_pct": round(100 - used_pct, 1)}
        )
    return {"windows": windows} if windows else None


_FETCHERS = {
    "openrouter": _openrouter,
    "deepseek": _deepseek,
    "zai-coding": _zai_coding,
}


def _match(account: Any) -> str | None:
    """The fetcher for this account, by its actual base URL — preset accounts are all
    stored as provider 'openai' with a base override, so the provider name is useless."""
    base = account.base_url_override or ""
    host = (urlparse(base).hostname or "").lower() if base else ""
    if host == "openrouter.ai":
        return "openrouter"
    if host == "api.deepseek.com":
        return "deepseek"
    if host == "api.z.ai" and "/coding/" in base:
        return "zai-coding"
    return {"openrouter": "openrouter", "deepseek": "deepseek", "zai-coding-plan": "zai-coding"}.get(account.provider)


async def fetch(account: Any, api_key: str) -> dict[str, Any] | None:
    """The provider's own balance/limits for this account, cached 5 minutes."""
    which = _match(account)
    fetcher = _FETCHERS.get(which or "")
    if fetcher is None or not api_key:
        return None
    cached = _CACHE.get(account.id)
    if cached is not None and time.monotonic() - cached[0] < TTL:
        return cached[1]
    try:
        result = await fetcher(account, api_key, {})
    except (httpx.HTTPError, ValueError, TypeError):
        result = None
    if result is not None:
        _CACHE[account.id] = (time.monotonic(), result)
    return result
