"""Model catalog + prices: local store, refresh job, new-model flags (FR-011/FR-015)."""

from __future__ import annotations

from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from aiswap.models import Account, CatalogEntry, CatalogSync, iso_now

NEW_MODEL_GRACE = None  # entries start as "new"; mapping flips to known (management layer)


async def known_model_ids(session: AsyncSession, provider: str) -> set[str]:
    rows = (
        await session.execute(select(CatalogEntry.model_id).where(CatalogEntry.provider == provider))
    ).scalars().all()
    return set(rows)


async def upsert_entry(
    session: AsyncSession,
    provider: str,
    model_id: str,
    display_name: str = "",
    context_window: int | None = None,
) -> str:
    """Insert or update; returns status ('known' when already present, 'new' when fresh)."""
    entry = await session.get(CatalogEntry, (provider, model_id))
    if entry is not None:
        if entry.status == "retired":
            entry.status = "known"
        entry.last_seen = iso_now()
        session.add(entry)
        await session.flush()
        return "known"
    session.add(
        CatalogEntry(
            provider=provider,
            model_id=model_id,
            display_name=display_name,
            context_window=context_window,
            status="new",
            first_seen=iso_now(),
            last_seen=iso_now(),
        )
    )
    await session.flush()
    return "new"


async def mark_missing_retired(session: AsyncSession, provider: str, seen: set[str]) -> int:
    rows = (
        await session.execute(select(CatalogEntry).where(CatalogEntry.provider == provider))
    ).scalars().all()
    retired = 0
    for entry in rows:
        if entry.model_id not in seen and entry.status != "retired":
            entry.status = "retired"
            session.add(entry)
            retired += 1
    await session.flush()
    return retired


async def refresh_openai_compat(session: AsyncSession, account: Account) -> tuple[int, str]:  # noqa: PLR6301
    """Pull model list from an OpenAI-compatible base_url (mock/self-hosted/openrouter-style)."""
    if not account.base_url_override:
        return 0, "no base_url; provider-native refresh pending catalog-adapters milestone"
    key_ref_json = account.secret_refs
    from json import loads  # noqa: PLC0415

    key_ref = loads(key_ref_json).get("api_key")
    headers = {}
    if key_ref:
        from aiswap import secrets as secrets_mod  # noqa: PLC0415

        key = secrets_mod.get_secret(key_ref)
        if key:
            headers["Authorization"] = f"Bearer {key}"
    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.get(f"{account.base_url_override.rstrip('/')}/models", headers=headers)
    if response.status_code != 200:
        return 0, f"fetch failed: HTTP {response.status_code}"
    data = response.json().get("data", [])
    seen: set[str] = set()
    fresh = 0
    for item in data:
        model_id = item.get("id") if isinstance(item, dict) else str(item)
        if not model_id:
            continue
        seen.add(model_id)
        display = str(item.get("owned_by", "")) if isinstance(item, dict) else ""
        status = await upsert_entry(session, account.provider, model_id, display)
        if status == "new":
            fresh += 1
    await mark_missing_retired(session, account.provider, seen)
    return fresh, f"{len(seen)} models"


async def refresh_all(session: AsyncSession) -> list[dict[str, Any]]:
    accounts = (await session.execute(select(Account))).scalars().all()
    results: list[dict[str, Any]] = []
    for account in accounts:
        try:
            fresh, detail = await refresh_openai_compat(session, account)
            session.add(CatalogSync(provider=account.provider, ran_at=iso_now(), result="ok", detail=detail))
            results.append({"provider": account.provider, "result": "ok", "new": str(fresh), "detail": detail})
        except Exception as exc:  # noqa: BLE001 — sync failures are recorded, not fatal
            session.add(
                CatalogSync(provider=account.provider, ran_at=iso_now(), result="error", detail=str(exc)[:500])
            )
            results.append({"provider": account.provider, "result": "error", "detail": str(exc)})
    await session.flush()
    return results
