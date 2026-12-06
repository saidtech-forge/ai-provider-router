"""Model catalog: per-account model lists, refresh job, new/known/retired status (FR-011, FR-015).

Rows are keyed by `catalog_key(account)`: the account label for custom endpoints, the
provider otherwise. Several accounts can share one routing protocol (e.g. all
OpenAI-compatible) while serving different models, so keying by routing provider alone
merges their lists and makes each refresh retire the other accounts' models.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from aiswap import secrets
from aiswap.models import Account, CatalogEntry, CatalogSync, PoolEntry, iso_now


class CatalogFetchError(Exception):
    """The account's model listing could not be retrieved."""


NATIVE_MODELS: dict[str, dict[str, Any]] = {
    "anthropic": {
        "url": "https://api.anthropic.com/v1/models",
        "headers": lambda key: {"x-api-key": key, "anthropic-version": "2023-06-01"},
    },
    "openai": {
        "url": "https://api.openai.com/v1/models",
        "headers": lambda key: {"Authorization": f"Bearer {key}"},
    },
    "gemini": {
        "url": "https://generativelanguage.googleapis.com/v1beta/models",
        "headers": lambda key: {"x-goog-api-key": key},
    },
}


def catalog_key(account: Account) -> str:
    return account.label if account.base_url_override else account.provider


def listing_target(account: Account) -> tuple[str, dict[str, str]] | None:
    """(url, headers) of the account's model listing, or None when no listing is known."""
    key_ref = json.loads(account.secret_refs).get("api_key")
    api_key = secrets.get_secret(key_ref) if key_ref else None
    if account.base_url_override:
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        return f"{account.base_url_override.rstrip('/')}/models", headers
    native = NATIVE_MODELS.get(account.provider)
    if native is None or not api_key:
        return None
    return native["url"], native["headers"](api_key)


def _parse_model_ids(payload: Any) -> list[tuple[str, str]]:
    """Accept the OpenAI/Anthropic shape ({"data": [{"id": ...}]}) and Gemini's ({"models": [{"name": "models/x"}]})."""
    items: Any = payload
    if isinstance(payload, dict):
        items = payload.get("data", payload.get("models", []))
    if not isinstance(items, list):
        return []
    parsed: list[tuple[str, str]] = []
    for item in items:
        if isinstance(item, str):
            parsed.append((item, ""))
        elif isinstance(item, dict):
            model_id = item.get("id") or str(item.get("name") or "").removeprefix("models/")
            if model_id:
                display = item.get("display_name") or item.get("displayName") or ""
                parsed.append((str(model_id), str(display)))
    return parsed


async def upsert_entry(session: AsyncSession, provider: str, model_id: str, display_name: str = "") -> str:
    """Insert or touch a row; returns 'new' only when the row was created."""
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
            status="new",
            first_seen=iso_now(),
            last_seen=iso_now(),
        )
    )
    await session.flush()
    return "new"


async def mark_missing_retired(session: AsyncSession, provider: str, seen: set[str]) -> int:
    rows = (await session.execute(select(CatalogEntry).where(CatalogEntry.provider == provider))).scalars().all()
    retired = 0
    for entry in rows:
        if entry.model_id not in seen and entry.status != "retired":
            entry.status = "retired"
            session.add(entry)
            retired += 1
    await session.flush()
    return retired


async def mark_mapped(session: AsyncSession) -> int:
    """A model stops being 'new' once a pool is named after it."""
    groups = set((await session.execute(select(PoolEntry.group_name).distinct())).scalars().all())
    if not groups:
        return 0
    rows = (
        await session.execute(
            select(CatalogEntry).where(CatalogEntry.status == "new", CatalogEntry.model_id.in_(groups))
        )
    ).scalars().all()
    for entry in rows:
        entry.status = "known"
    await session.flush()
    return len(rows)


async def routable_models(session: AsyncSession) -> list[tuple[str, str]]:
    """(model id, display name) a caller can request: pinned pool names plus every listed model."""
    names = {group: "" for group in (await session.execute(select(PoolEntry.group_name).distinct())).scalars().all()}
    rows = (await session.execute(select(CatalogEntry).where(CatalogEntry.status != "retired"))).scalars().all()
    for entry in rows:
        if not names.get(entry.model_id):
            names[entry.model_id] = entry.display_name
    return sorted(names.items())


async def refresh_account(session: AsyncSession, account: Account) -> tuple[int, str]:
    """Refresh one account's model list under its catalog key. Raises CatalogFetchError."""
    target = listing_target(account)
    if target is None:
        raise CatalogFetchError("no model listing available for this provider yet")
    url, headers = target
    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.get(url, headers=headers)
    if response.status_code != 200:
        raise CatalogFetchError(f"fetch failed: HTTP {response.status_code}")
    key = catalog_key(account)
    seen: set[str] = set()
    fresh = 0
    for model_id, display in _parse_model_ids(response.json()):
        seen.add(model_id)
        if await upsert_entry(session, key, model_id, display) == "new":
            fresh += 1
    await mark_missing_retired(session, key, seen)
    return fresh, f"{len(seen)} model{'s' if len(seen) != 1 else ''}"


async def refresh_all(session: AsyncSession) -> list[dict[str, Any]]:
    accounts = (await session.execute(select(Account))).scalars().all()
    results: list[dict[str, Any]] = []
    for account in accounts:
        key = catalog_key(account)
        try:
            fresh, detail = await refresh_account(session, account)
        except Exception as exc:  # noqa: BLE001 — one account failing must not stop the others
            session.add(CatalogSync(provider=key, ran_at=iso_now(), result="error", detail=str(exc)[:500]))
            results.append({"provider": key, "result": "error", "detail": str(exc)})
            continue
        session.add(CatalogSync(provider=key, ran_at=iso_now(), result="ok", detail=detail))
        results.append({"provider": key, "result": "ok", "new": fresh, "detail": detail})
    live_keys = {catalog_key(account) for account in accounts}
    for entry in (await session.execute(select(CatalogEntry))).scalars().all():
        if entry.provider not in live_keys:
            await session.delete(entry)
    for sync in (await session.execute(select(CatalogSync))).scalars().all():
        if sync.provider not in live_keys:
            await session.delete(sync)
    await mark_mapped(session)
    await session.flush()
    return results
