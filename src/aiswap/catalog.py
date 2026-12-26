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
from sqlalchemy import delete, select, update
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


async def rename_account(session: AsyncSession, account: Account, label: str) -> bool:
    """Rename an account and move its catalogue with it (rows are keyed by label). False when taken."""
    if label == account.label:
        return True
    if (await session.execute(select(Account.id).where(Account.label == label))).first() is not None:
        return False
    await session.execute(delete(CatalogEntry).where(CatalogEntry.provider == label))
    await session.execute(update(CatalogEntry).where(CatalogEntry.provider == account.label).values(provider=label))
    account.label = label
    return True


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


CAPABILITY_ORDER = ("reasoning", "tools", "vision", "pdf", "structured", "web_search", "audio")


def _supported(node: Any) -> bool:
    return isinstance(node, dict) and bool(node.get("supported"))


def listed_details(item: dict[str, Any]) -> dict[str, Any]:
    """Capabilities, limits and description a provider states in its own model listing.

    Handles OpenCode (capabilities.{tools,reasoning}.supported, modalities, limit, description),
    Anthropic (capabilities.{thinking,effort,image_input,pdf_input,structured_outputs}, max_input_tokens,
    max_tokens), Gemini (thinking, inputTokenLimit, outputTokenLimit, description) and OpenRouter
    (supported_parameters, architecture.input_modalities, context_length, description).
    """
    caps: set[str] = set()
    raw = item.get("capabilities")
    if isinstance(raw, dict):
        if _supported(raw.get("reasoning")) or _supported(raw.get("thinking")) or _supported(raw.get("effort")):
            caps.add("reasoning")
        if _supported(raw.get("tools")) or _supported(raw.get("tool_use")) or _supported(raw.get("server_tools")):
            caps.add("tools")
        if _supported(raw.get("image_input")) or _supported(raw.get("vision")):
            caps.add("vision")
        if _supported(raw.get("pdf_input")):
            caps.add("pdf")
        if _supported(raw.get("structured_outputs")):
            caps.add("structured")
    if item.get("thinking") is True:
        caps.add("reasoning")
    params = item.get("supported_parameters")
    if isinstance(params, list):
        if "tools" in params:
            caps.add("tools")
        if "reasoning" in params or "include_reasoning" in params:
            caps.add("reasoning")
        if "structured_outputs" in params or "response_format" in params:
            caps.add("structured")
    modalities = item.get("modalities") or {}
    inputs = list(modalities.get("input") or []) if isinstance(modalities, dict) else []
    architecture = item.get("architecture") or {}
    if isinstance(architecture, dict):
        inputs += list(architecture.get("input_modalities") or [])
    if any(str(kind).startswith("image") for kind in inputs):
        caps.add("vision")
    if any("pdf" in str(kind) or kind == "file" for kind in inputs):
        caps.add("pdf")
    if any(str(kind).startswith("audio") for kind in inputs):
        caps.add("audio")
    limit: dict[str, Any] = item["limit"] if isinstance(item.get("limit"), dict) else {}
    context = (
        limit.get("context")
        or item.get("max_input_tokens")
        or item.get("inputTokenLimit")
        or item.get("context_length")
    )
    output = limit.get("output") or item.get("max_tokens") or item.get("outputTokenLimit")
    top_provider: dict[str, Any] = item["top_provider"] if isinstance(item.get("top_provider"), dict) else {}
    output = output or top_provider.get("max_completion_tokens")
    return {
        "capabilities": caps,
        "context_window": int(context) if isinstance(context, int | float) else None,
        "max_output": int(output) if isinstance(output, int | float) else None,
        "description": str(item.get("description") or "")[:300],
    }


def _table_entry(account: Account, model_id: str) -> dict[str, Any] | None:
    import litellm  # noqa: PLC0415

    for prefix in ["", f"{account.label}/", f"{account.provider}/", f"{account.label.split('-')[0]}/"]:
        entry = litellm.model_cost.get(f"{prefix}{model_id}")
        if entry:
            return dict(entry)
    return None


def table_details(account: Account, model_id: str) -> dict[str, Any]:
    """Fallback capabilities and limits from LiteLLM's model table (supports_reasoning, …)."""
    entry = _table_entry(account, model_id) or {}
    flags = {
        "reasoning": "supports_reasoning",
        "tools": "supports_function_calling",
        "vision": "supports_vision",
        "pdf": "supports_pdf_input",
        "structured": "supports_response_schema",
        "web_search": "supports_web_search",
        "audio": "supports_audio_input",
    }
    return {
        "capabilities": {name for name, key in flags.items() if entry.get(key)},
        "context_window": entry.get("max_input_tokens"),
        "max_output": entry.get("max_output_tokens"),
        "description": "",
    }


def merge_details(listed: dict[str, Any], table: dict[str, Any]) -> dict[str, Any]:
    """The provider's own statement wins; the table only fills what the listing leaves out."""
    caps = set(listed.get("capabilities") or set()) | set(table.get("capabilities") or set())
    return {
        "capabilities": json.dumps([c for c in CAPABILITY_ORDER if c in caps]),
        "context_window": listed.get("context_window") or table.get("context_window"),
        "max_output": listed.get("max_output") or table.get("max_output"),
        "description": listed.get("description") or "",
    }


OLLAMA_PORT = 11434
OLLAMA_CAPABILITIES = {"tools": "tools", "thinking": "reasoning", "vision": "vision", "audio": "audio"}


def ollama_root(account: Account) -> str | None:
    """The native API root of an Ollama server (its OpenAI endpoint is <root>/v1), else None."""
    from urllib.parse import urlparse  # noqa: PLC0415

    url = account.base_url_override or ""
    parsed = urlparse(url)
    if parsed.port != OLLAMA_PORT:
        return None
    return url.rstrip("/").removesuffix("/v1")


async def ollama_details(root: str, model_id: str) -> dict[str, Any] | None:
    """Capabilities and context length from Ollama's /api/show (e.g. ["completion", "tools", "thinking"]).

    None when Ollama answers 410 Gone: a cloud model it has retired, which still sits in the local list.
    """
    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.post(f"{root}/api/show", json={"model": model_id})
    if response.status_code == 410:
        return None
    if response.status_code != 200:
        return {}
    body = response.json()
    caps = {OLLAMA_CAPABILITIES[c] for c in body.get("capabilities") or [] if c in OLLAMA_CAPABILITIES}
    info = body.get("model_info") or {}
    context = next((v for k, v in info.items() if k.endswith(".context_length") and isinstance(v, int)), None)
    return {"capabilities": caps, "context_window": context, "max_output": None, "description": ""}


async def listing_request(account: Account) -> tuple[str, dict[str, str]] | None:
    """Like listing_target, but a subscription login first obtains a fresh access token."""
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
            parsed.append({"id": item, "display": "", "prices": None, "details": {}})
        elif isinstance(item, dict):
            if item.get("visibility") not in (None, "list"):
                continue  # ChatGPT's list also carries hidden models
            model_id = item.get("id") or item.get("slug") or str(item.get("name") or "").removeprefix("models/")
            if model_id:
                display = item.get("display_name") or item.get("displayName") or item.get("name") or ""
                if display == model_id or display.startswith("models/"):
                    display = ""
                parsed.append(
                    {
                        "id": str(model_id),
                        "display": str(display),
                        "prices": listed_prices(item),
                        "details": listed_details(item),
                    }
                )
    return parsed


def _parse_model_ids(payload: Any) -> list[tuple[str, str]]:
    return [(m["id"], m["display"]) for m in _parse_models(payload)]


async def upsert_entry(
    session: AsyncSession,
    provider: str,
    model_id: str,
    display_name: str = "",
    prices: dict[str, int | None] | None = None,
    details: dict[str, Any] | None = None,
) -> str:
    """Insert or touch a row; returns 'new' only when the row was created."""
    fields = {**(prices or {}), **(details or {})}
    entry = await session.get(CatalogEntry, (provider, model_id))
    if entry is not None:
        if entry.status == "retired":
            entry.status = "known"
        entry.last_seen = iso_now()
        for field, value in fields.items():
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
            **fields,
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
    """(model id, display name) a caller can request: model groups, pinned pools, every listed model."""
    from aiswap.models import ModelGroup, ModelGroupAlias  # noqa: PLC0415

    names = {group: "" for group in (await session.execute(select(PoolEntry.group_name).distinct())).scalars().all()}
    names |= {
        name: "" for name in (await session.execute(select(ModelGroup.name))).scalars().all()
    }
    names |= {alias.alias: "" for alias in (await session.execute(select(ModelGroupAlias))).scalars().all()}
    rows = (await session.execute(select(CatalogEntry).where(CatalogEntry.status != "retired"))).scalars().all()
    accounts = (await session.execute(select(Account))).scalars().all()
    unverified = {catalog_key(a) for a in accounts if a.state == "unverified"}
    unverified -= {catalog_key(a) for a in accounts if a.state != "unverified"}
    for entry in rows:
        if entry.provider not in unverified and not names.get(entry.model_id):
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
        (
            await session.execute(
                select(CatalogEntry).where(CatalogEntry.provider.in_(anthropic_keys), CatalogEntry.status != "retired")
            )
        )
        .scalars()
        .all()
    )
    alias_details = merge_details({"capabilities": {"reasoning", "vision", "pdf"}}, {})
    models: dict[str, tuple[str, dict[str, Any]]] = {
        alias: (f"Claude {alias} (latest)", alias_details) for alias in ALIASES
    }
    key = catalog_key(account)
    for row in (await session.execute(select(CatalogEntry).where(CatalogEntry.provider == key))).scalars().all():
        if row.model_id.startswith("claude"):  # learned from the CLI earlier: keep it until it stops resolving
            models.setdefault(
                row.model_id,
                (
                    row.display_name,
                    {
                        "capabilities": row.capabilities,
                        "context_window": row.context_window,
                        "max_output": row.max_output,
                        "description": row.description,
                    },
                ),
            )
    for row in listed:
        if row.model_id.startswith("claude"):
            details = {
                "capabilities": row.capabilities,
                "context_window": row.context_window,
                "max_output": row.max_output,
                "description": row.description,
            }
            models[row.model_id] = (row.display_name, details)
    key = catalog_key(account)
    fresh = 0
    for model_id, (display, details) in models.items():
        if await upsert_entry(session, key, model_id, display, None, details) == "new":
            fresh += 1
    await mark_missing_retired(session, key, set(models))
    return fresh, f"{len(models)} models"


async def add_learned_models(session: AsyncSession) -> int:
    """Models a Claude plan's CLI reported in real use (an alias resolved to a new id) join its catalogue,
    with details copied from an Anthropic API row of the same model when there is one."""
    from aiswap import relay  # noqa: PLC0415

    added = 0
    for account_id, model_id in list(relay.LEARNED):
        relay.LEARNED.discard((account_id, model_id))
        account = await session.get(Account, account_id)
        if account is None or account.provider != "claude-cli":
            continue
        key = catalog_key(account)
        if await session.get(CatalogEntry, (key, model_id)) is not None:
            continue
        source = (
            (await session.execute(select(CatalogEntry).where(CatalogEntry.model_id == model_id).limit(1)))
            .scalars()
            .first()
        )
        details = (
            {
                "capabilities": source.capabilities,
                "context_window": source.context_window,
                "max_output": source.max_output,
                "description": source.description,
            }
            if source
            else merge_details({"capabilities": {"reasoning", "vision", "pdf"}}, {})
        )
        await upsert_entry(session, key, model_id, source.display_name if source else "", None, details)
        added += 1
    return added


async def refresh_account(session: AsyncSession, account: Account) -> tuple[int, str]:
    """Refresh one account's model list under its catalog key. Raises CatalogFetchError."""
    if account.provider == "claude-cli":
        return await _refresh_claude_cli(session, account)
    if account.provider == "codex":
        from aiswap import codex_cli  # noqa: PLC0415

        key = catalog_key(account)
        listed: set[str] = set()
        for model in codex_cli.plan_models():
            model_id = str(model.get("id") or "")
            if model_id:
                listed.add(model_id)
                await upsert_entry(session, key, model_id, "", None, {})
        await mark_missing_retired(session, key, listed)
        return 0, f"{len(listed)} model{'s' if len(listed) != 1 else ''} (plan defaults)"
    if account.provider == "chatgpt":
        from aiswap import chatgpt  # noqa: PLC0415

        token = await chatgpt.access_token(account)
        key = catalog_key(account)
        chatgpt_listed: set[str] = set()
        for model in await chatgpt.list_models(token):
            model_id = str(model.get("id") or "")
            if model_id:
                chatgpt_listed.add(model_id)
                await upsert_entry(session, key, model_id, "", None, {})
        await mark_missing_retired(session, key, chatgpt_listed)
        return 0, f"{len(chatgpt_listed)} model{'s' if len(chatgpt_listed) != 1 else ''}"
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
    ollama = ollama_root(account)
    for model in _parse_models(response.json()):
        model_id = model["id"]
        details_row = model["details"]
        if ollama:
            shown = await ollama_details(ollama, model_id)
            if shown is None:
                continue  # retired by Ollama: left out of `seen`, so it is marked retired and never routed
            details_row = {**shown, "description": details_row.get("description", "")}
        seen.add(model_id)
        prices = model["prices"] or (None if account.kind == "oauth_subscription" else table_prices(account, model_id))
        if ollama:
            # Local models cost nothing per token; :cloud ones are billed by Ollama at a price the gateway can't
            # see (LiteLLM lists every ollama/* model as $0, which is wrong for those).
            prices = dict.fromkeys(PRICE_FIELDS, 0) if "cloud" not in model_id else model["prices"]
        details = merge_details(details_row, table_details(account, model_id))
        if await upsert_entry(session, key, model_id, model["display"], prices, details) == "new":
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
                    **{
                        field: getattr(row, field)
                        for field in (*PRICE_FIELDS, "context_window", "max_output", "capabilities", "description")
                    },
                )
            )
            copied += 1
    await session.flush()
    return copied


async def refresh_all(session: AsyncSession) -> list[dict[str, Any]]:
    accounts = (await session.execute(select(Account))).scalars().all()
    await adopt_legacy_rows(session, list(accounts))
    await session.commit()  # never hold a write transaction across the provider calls below
    results: list[dict[str, Any]] = []
    # Claude plan accounts copy the Anthropic accounts' fresh list, so they go last.
    for account in sorted(accounts, key=lambda a: a.provider == "claude-cli"):
        key = catalog_key(account)
        try:
            fresh, detail = await refresh_account(session, account)
        except Exception as exc:  # noqa: BLE001 — one account failing must not stop the others
            session.add(CatalogSync(provider=key, ran_at=iso_now(), result="error", detail=str(exc)[:500]))
            results.append({"provider": key, "result": "error", "detail": str(exc)})
            await session.commit()
            continue
        session.add(CatalogSync(provider=key, ran_at=iso_now(), result="ok", detail=detail))
        results.append({"provider": key, "result": "ok", "new": fresh, "detail": detail})
        await session.commit()  # one account at a time: management writes stay possible during a refresh
    live_keys = {catalog_key(account) for account in accounts}
    for entry in (await session.execute(select(CatalogEntry))).scalars().all():
        if entry.provider not in live_keys:
            await session.delete(entry)
    for sync in (await session.execute(select(CatalogSync))).scalars().all():
        if sync.provider not in live_keys:
            await session.delete(sync)
    await mark_mapped(session)
    await session.commit()
    return results
