"""Model catalog: per-account model lists, refresh job, new/known/retired status (FR-011, FR-015).

Rows are keyed by `catalog_key(account)`, the account label. Several accounts can share one
provider or routing protocol while serving different models (two Anthropic keys on different
tiers, several OpenAI-compatible endpoints), so keying by provider merges their lists and
makes each refresh retire the other accounts' models.
"""

from __future__ import annotations

import json
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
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
    """One catalogue per account: two keys of the same provider can list different models."""
    return account.label


def display_provider(account: Account) -> str:
    """What the owner calls the provider: the endpoint's label for custom endpoints, else the provider."""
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


PRICE_FIELDS = ("price_in_micros", "price_out_micros", "cache_read_price_micros", "cache_write_price_micros")


def _micros_per_million(usd_per_million: Any) -> int | None:
    if usd_per_million is None:
        return None
    try:
        return int((Decimal(str(usd_per_million)) * 1_000_000).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    except (InvalidOperation, ValueError):
        return None


def listed_prices(item: dict[str, Any]) -> dict[str, int | None] | None:
    """Prices a provider publishes in its own model listing (USD per million tokens).

    OpenCode: cost.text.{input.price, input.cache.read/write, output.price}.
    OpenRouter style: pricing.{prompt, completion} in USD per token.
    """
    text = (item.get("cost") or {}).get("text") if isinstance(item.get("cost"), dict) else None
    if isinstance(text, dict) and isinstance(text.get("input"), dict) and isinstance(text.get("output"), dict):
        cache = text["input"].get("cache") or {}
        return {
            "price_in_micros": _micros_per_million(text["input"].get("price")),
            "price_out_micros": _micros_per_million(text["output"].get("price")),
            "cache_read_price_micros": _micros_per_million(cache.get("read")),
            "cache_write_price_micros": _micros_per_million(cache.get("write")),
        }
    pricing = item.get("pricing")
    if isinstance(pricing, dict) and "prompt" in pricing and "completion" in pricing:

        def per_token(value: Any) -> int | None:
            if value is None:
                return None
            try:
                return _micros_per_million(Decimal(str(value)) * 1_000_000)
            except (InvalidOperation, ValueError):
                return None

        return {
            "price_in_micros": per_token(pricing.get("prompt")),
            "price_out_micros": per_token(pricing.get("completion")),
            "cache_read_price_micros": per_token(pricing.get("input_cache_read")),
            "cache_write_price_micros": per_token(pricing.get("input_cache_write")),
        }
    return None


def table_prices(account: Account, model_id: str) -> dict[str, int | None] | None:
    """Fallback: LiteLLM's maintained price table (USD per token), looked up by the model id,
    then namespaced by the account label / provider / first label word (e.g. zai-coding-plan → zai/)."""
    import litellm  # noqa: PLC0415

    table = litellm.model_cost
    prefixes = ["", f"{account.label}/", f"{account.provider}/", f"{account.label.split('-')[0]}/"]
    for prefix in prefixes:
        entry = table.get(f"{prefix}{model_id}")
        if not entry or entry.get("input_cost_per_token") is None:
            continue

        def per_million(name: str, entry: dict[str, Any] = entry) -> int | None:
            value = entry.get(name)
            return None if value is None else _micros_per_million(Decimal(str(value)) * 1_000_000)

        return {
            "price_in_micros": per_million("input_cost_per_token"),
            "price_out_micros": per_million("output_cost_per_token"),
            "cache_read_price_micros": per_million("cache_read_input_token_cost"),
            "cache_write_price_micros": per_million("cache_creation_input_token_cost"),
        }
    return None


async def listing_request(account: Account) -> tuple[str, dict[str, str]] | None:
    """Like listing_target, but a subscription login first obtains a fresh access token."""
    if account.kind == "oauth_subscription":
        from aiswap import chatgpt  # noqa: PLC0415

        return chatgpt.MODELS_URL, {"Authorization": f"Bearer {await chatgpt.access_token(account)}"}
    return listing_target(account)


def _parse_models(payload: Any) -> list[dict[str, Any]]:
    """Accept the OpenAI/Anthropic shape ({"data": [{"id": ...}]}) and Gemini's ({"models": [{"name": "models/x"}]})."""
    items: Any = payload
    if isinstance(payload, dict):
        items = payload.get("data", payload.get("models", []))
    if not isinstance(items, list):
        return []
    parsed: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, str):
            parsed.append({"id": item, "display": "", "prices": None})
        elif isinstance(item, dict):
            if item.get("visibility") not in (None, "list"):
                continue  # ChatGPT's list also carries hidden models
            model_id = item.get("id") or item.get("slug") or str(item.get("name") or "").removeprefix("models/")
            if model_id:
                display = item.get("display_name") or item.get("displayName") or item.get("name") or ""
                if display == model_id or display.startswith("models/"):
                    display = ""
                parsed.append({"id": str(model_id), "display": str(display), "prices": listed_prices(item)})
    return parsed


def _parse_model_ids(payload: Any) -> list[tuple[str, str]]:
    return [(m["id"], m["display"]) for m in _parse_models(payload)]


async def upsert_entry(
    session: AsyncSession,
    provider: str,
    model_id: str,
    display_name: str = "",
    prices: dict[str, int | None] | None = None,
) -> str:
    """Insert or touch a row; returns 'new' only when the row was created."""
    entry = await session.get(CatalogEntry, (provider, model_id))
    if entry is not None:
        if entry.status == "retired":
            entry.status = "known"
        entry.last_seen = iso_now()
        for field, value in (prices or {}).items():
            setattr(entry, field, value)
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
            **(prices or {}),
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
        (
            await session.execute(
                select(CatalogEntry).where(CatalogEntry.status == "new", CatalogEntry.model_id.in_(groups))
            )
        )
        .scalars()
        .all()
    )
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


async def _refresh_claude_cli(session: AsyncSession, account: Account) -> tuple[int, str]:
    """The CLI has no model list: it takes its aliases plus every Claude model an Anthropic
    API-key account lists (the plan serves the same model family)."""
    from aiswap.claude_cli import ALIASES  # noqa: PLC0415

    anthropic_keys = {
        catalog_key(a)
        for a in (await session.execute(select(Account).where(Account.provider == "anthropic"))).scalars().all()
    }
    listed = (
        await session.execute(
            select(CatalogEntry.model_id, CatalogEntry.display_name).where(
                CatalogEntry.provider.in_(anthropic_keys), CatalogEntry.status != "retired"
            )
        )
    ).all()
    models = {alias: f"Claude {alias} (latest)" for alias in ALIASES}
    models.update({model_id: display for model_id, display in listed if model_id.startswith("claude")})
    key = catalog_key(account)
    fresh = 0
    for model_id, display in models.items():
        if await upsert_entry(session, key, model_id, display) == "new":
            fresh += 1
    await mark_missing_retired(session, key, set(models))
    return fresh, f"{len(models)} models"


async def refresh_account(session: AsyncSession, account: Account) -> tuple[int, str]:
    """Refresh one account's model list under its catalog key. Raises CatalogFetchError."""
    if account.provider == "claude-cli":
        return await _refresh_claude_cli(session, account)
    target = await listing_request(account)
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
    for model in _parse_models(response.json()):
        model_id = model["id"]
        seen.add(model_id)
        prices = model["prices"] or (None if account.kind == "oauth_subscription" else table_prices(account, model_id))
        if await upsert_entry(session, key, model_id, model["display"], prices) == "new":
            fresh += 1
    await mark_missing_retired(session, key, seen)
    return fresh, f"{len(seen)} model{'s' if len(seen) != 1 else ''}"


async def adopt_legacy_rows(session: AsyncSession, accounts: list[Account]) -> int:
    """Older versions keyed native-provider rows by the provider name. Copy them under each
    account's own key once, so a refresh keeps their status instead of flagging everything new."""
    keys = {catalog_key(account) for account in accounts}
    copied = 0
    for account in accounts:
        key, legacy = catalog_key(account), account.provider
        if legacy in keys or account.base_url_override:
            continue
        has_own = (
            await session.execute(select(CatalogEntry.model_id).where(CatalogEntry.provider == key).limit(1))
        ).first()
        if has_own:
            continue
        old_rows = (await session.execute(select(CatalogEntry).where(CatalogEntry.provider == legacy))).scalars().all()
        for row in old_rows:
            session.add(
                CatalogEntry(
                    provider=key,
                    model_id=row.model_id,
                    display_name=row.display_name,
                    status=row.status,
                    first_seen=row.first_seen,
                    last_seen=row.last_seen,
                    **{field: getattr(row, field) for field in (*PRICE_FIELDS, "context_window")},
                )
            )
            copied += 1
    await session.flush()
    return copied


async def refresh_all(session: AsyncSession) -> list[dict[str, Any]]:
    accounts = (await session.execute(select(Account))).scalars().all()
    await adopt_legacy_rows(session, list(accounts))
    results: list[dict[str, Any]] = []
    # Claude plan accounts copy the Anthropic accounts' fresh list, so they go last.
    for account in sorted(accounts, key=lambda a: a.provider == "claude-cli"):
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
