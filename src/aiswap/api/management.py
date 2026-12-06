"""Management REST API for dashboard + CLI (contracts/management-api.md)."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import func, select

from aiswap import catalog, secrets
from aiswap import cooldown as cooldown_mod
from aiswap import router as pool_router
from aiswap.audit import audit
from aiswap.config import Settings, set_setting
from aiswap.models import (
    Account,
    AccountQuota,
    CatalogEntry,
    CatalogSync,
    Cooldown,
    PoolEntry,
    UsageEvent,
)
from aiswap.notifier import list_notifications, mark_read
from aiswap.proxy.context import guard

router = APIRouter(prefix="/api", dependencies=[Depends(guard)])

OAUTH_SPIKE_STATUS = "planned for v0.2 (OAuth feasibility spike)"


def _state(request: Request) -> Any:
    return request.app.state.gateway


def _account_view(account: Account, remaining: int = 0) -> dict[str, Any]:
    from urllib.parse import urlparse  # noqa: PLC0415

    display = account.provider
    if account.provider == "openai" and account.base_url_override:
        host = urlparse(account.base_url_override).hostname or ""
        display = host.removeprefix("api.").removeprefix("www.") or account.provider
    return {
        "id": account.id,
        "provider": account.provider,
        "display_provider": display,
        "label": account.label,
        "kind": account.kind,
        "state": account.state,
        "disabled_reason": account.disabled_reason,
        "tos_ack": account.tos_ack,
        "cooldown_remaining_s": remaining,
        "base_url_override": account.base_url_override,
    }


@router.get("/status")
async def status(request: Request) -> dict[str, Any]:
    state = _state(request)
    async with state.session_factory() as session:
        await pool_router.expire_cooldowns(session)
        accounts = (await session.execute(select(Account))).scalars().all()
        cooldowns = (await session.execute(select(Cooldown))).scalars().all()
        remaining_by_account = {
            row.account_id: cooldown_mod.remaining_s(row.started_mono, row.duration_s)
            for row in cooldowns
        }
        sync = (
            await session.execute(select(CatalogSync).order_by(CatalogSync.id.desc()).limit(1))
        ).scalars().first()
    return {
        "version": "0.1.0",
        "proxy_up": True,
        "port": state.settings.port,
        "accounts": [_account_view(a, remaining_by_account.get(a.id, 0)) for a in accounts],
        "cooldowns": [
            {"account_id": c.account_id, "remaining_s": remaining_by_account.get(c.account_id, 0), "reason": c.reason}
            for c in cooldowns
        ],
        "catalog_freshness": sync.ran_at if sync else None,
        "oauth_support": OAUTH_SPIKE_STATUS,
    }


@router.get("/doctor")
async def doctor(request: Request) -> dict[str, Any]:
    state = _state(request)
    checks: list[dict[str, Any]] = []
    async with state.session_factory() as session:
        try:
            await session.execute(select(func.count()).select_from(Account))
            checks.append({"name": "database", "ok": True, "detail": "reachable"})
        except Exception as exc:  # noqa: BLE001
            checks.append({"name": "database", "ok": False, "detail": str(exc)})
        try:
            secrets.get_secret("account:0:api_key")
            checks.append({"name": "keyring", "ok": True, "detail": "OS store reachable"})
        except Exception as exc:  # noqa: BLE001
            checks.append({"name": "keyring", "ok": False, "detail": str(exc)})
        accounts = (await session.execute(select(Account))).scalars().all()
        for account in accounts:
            if account.base_url_override:
                from json import loads  # noqa: PLC0415

                key_ref = loads(account.secret_refs).get("api_key")
                key = secrets.get_secret(key_ref) if key_ref else None
                try:
                    async with __import__("httpx").AsyncClient(timeout=8) as client:
                        response = await client.get(
                            f"{account.base_url_override.rstrip('/')}/models",
                            headers={"Authorization": f"Bearer {key}"} if key else {},
                        )
                    ok = response.status_code < 500
                    checks.append(
                        {"name": f"account:{account.label}", "ok": ok, "detail": f"HTTP {response.status_code}"}
                    )
                except Exception as exc:  # noqa: BLE001
                    checks.append({"name": f"account:{account.label}", "ok": False, "detail": str(exc)})
            else:
                checks.append(
                    {"name": f"account:{account.label}", "ok": True, "detail": "provider-native check pending"}
                )
        sync = (
            await session.execute(select(CatalogSync).order_by(CatalogSync.id.desc()).limit(1))
        ).scalars().first()
        checks.append(
            {
                "name": "catalog",
                "ok": sync is not None and sync.result == "ok",
                "detail": sync.detail if sync else "never refreshed",
            }
        )
    checks.append({"name": "oauth_subscriptions", "ok": True, "detail": OAUTH_SPIKE_STATUS})
    return {"checks": checks}


class AccountIn(BaseModel):
    provider: str
    label: str
    kind: str = "api_key"
    api_key: str | None = None
    base_url_override: str | None = None


@router.get("/accounts")
async def list_accounts(request: Request) -> list[dict[str, Any]]:
    state = _state(request)
    async with state.session_factory() as session:
        await pool_router.expire_cooldowns(session)
        cooldowns = (await session.execute(select(Cooldown))).scalars().all()
        remaining_by_account = {
            c.account_id: cooldown_mod.remaining_s(c.started_mono, c.duration_s) for c in cooldowns
        }
        accounts = (await session.execute(select(Account).order_by(Account.id))).scalars().all()
        quotas = (await session.execute(select(AccountQuota))).scalars().all()
        quotas_by_account: dict[int, list[dict[str, Any]]] = {}
        for quota in quotas:
            quotas_by_account.setdefault(quota.account_id, []).append(
                {"kind": quota.kind, "limit_value": quota.limit_value, "on_breach": quota.on_breach}
            )
        views = []
        for account in accounts:
            view = _account_view(account, remaining_by_account.get(account.id, 0))
            view["quotas"] = quotas_by_account.get(account.id, [])
            views.append(view)
    return views


@router.post("/accounts", status_code=201, response_model=None)
async def add_account(request: Request, body: AccountIn) -> dict[str, Any] | JSONResponse:
    state = _state(request)
    async with state.session_factory() as session:
        exists = (
            await session.execute(select(Account).where(Account.label == body.label))
        ).scalars().first()
        if exists is not None:
            return JSONResponse({"detail": f"label '{body.label}' already exists"}, status_code=409)
        if body.kind == "oauth_subscription":
            return JSONResponse(
                {"detail": f"subscription logins are {OAUTH_SPIKE_STATUS}"}, status_code=422
            )
        if not body.api_key:
            return JSONResponse({"detail": "api_key required"}, status_code=422)
        account = Account(provider=body.provider, label=body.label, kind="api_key", state="unverified")
        if body.base_url_override:
            account.base_url_override = body.base_url_override
        session.add(account)
        await session.flush()
        refs = secrets.refs_for(account.id, ["api_key"])
        account.secret_refs = refs
        secrets.set_secret(account.id, "api_key", body.api_key)
        await audit(session, "dashboard", "accounts.add", f"account:{account.id}", body.label)
        await session.commit()
        return _account_view(account)


@router.post("/accounts/scan", response_model=None)
async def scan_pc(request: Request, dry_run: bool = False) -> dict[str, Any] | JSONResponse:
    """Scan the PC for existing credentials; imports new ones unless dry_run."""
    from aiswap.discovery import import_new  # noqa: PLC0415
    from aiswap.discovery import scan as pc_scan

    state = _state(request)
    result = pc_scan()
    async with state.session_factory() as session:
        if dry_run:
            imported = []
        else:
            imported = await import_new(session, result)
            await session.commit()
    return {
        "found": [
            {
                "provider": c.provider,
                "label": c.label,
                "masked": c.masked(),
                "base_url": c.base_url,
                "source": c.source,
            }
            for c in result.candidates
        ],
        "notes": result.notes,
        "imported": [c.label for c in imported],
    }


class AccountPatch(BaseModel):
    label: str | None = None
    enabled: bool | None = None
    tos_ack: bool | None = None


@router.patch("/accounts/{account_id}", response_model=None)
async def patch_account(request: Request, account_id: int, body: AccountPatch) -> dict[str, Any] | JSONResponse:
    state = _state(request)
    async with state.session_factory() as session:
        account = await session.get(Account, account_id)
        if account is None:
            return JSONResponse({"detail": "not found"}, status_code=404)
        if body.label:
            account.label = body.label
        if body.tos_ack is not None:
            account.tos_ack = body.tos_ack
        if body.enabled is not None:
            if body.enabled:
                if account.kind == "oauth_subscription" and not account.tos_ack:
                    account.state = "unsupported"
                    account.disabled_reason = "terms acknowledgment required; login spike pending"
                elif account.state == "disabled":
                    account.state = "active"
                    account.disabled_reason = None
                    await pool_router.clear_pool_state(session, account.id)
            else:
                account.state = "disabled"
                account.disabled_reason = "disabled by owner"
        await audit(session, "dashboard", "accounts.edit", f"account:{account_id}", body.model_dump_json())
        await session.commit()
        return _account_view(account)


@router.delete("/accounts/{account_id}", response_model=None)
async def delete_account(request: Request, account_id: int, confirm: bool = False) -> dict[str, Any] | JSONResponse:
    state = _state(request)
    if not confirm:
        return JSONResponse({"detail": "confirm=true required"}, status_code=400)
    async with state.session_factory() as session:
        account = await session.get(Account, account_id)
        if account is None:
            return JSONResponse({"detail": "not found"}, status_code=404)
        secrets.delete_account_secrets(account.secret_refs)
        entries = (
            await session.execute(select(PoolEntry).where(PoolEntry.account_id == account_id))
        ).scalars().all()
        for entry in entries:
            await session.delete(entry)
        await session.delete(account)
        await audit(session, "dashboard", "accounts.remove", f"account:{account_id}", account.label)
        await session.commit()
    return {"deleted": account_id}


PROVIDER_NATIVE_MODELS: dict[str, dict[str, Any]] = {
    # provider → {"url": ..., "headers": fn(key) -> dict}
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


async def _provider_check(account: Account) -> tuple[bool, str]:
    """Cheap reachability check for accounts without a base_url override."""
    from json import loads  # noqa: PLC0415

    import httpx  # noqa: PLC0415

    key_ref = loads(account.secret_refs).get("api_key")
    key = secrets.get_secret(key_ref) if key_ref else None
    if not key:
        return False, "no credential stored"
    native = PROVIDER_NATIVE_MODELS.get(account.provider)
    if native is not None:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.get(native["url"], headers=native["headers"](key))
        ok = response.status_code < 500 and response.status_code != 401 and response.status_code != 403
        return ok, f"HTTP {response.status_code}"
    from aiswap.discovery import KNOWN_BASE_URLS  # noqa: PLC0415

    base = KNOWN_BASE_URLS.get(account.provider)
    if base:
        async with httpx.AsyncClient(timeout=15) as client:
            response = await client.get(
                f"{base.rstrip('/')}/models", headers={"Authorization": f"Bearer {key}"}
            )
        ok = response.status_code < 500 and response.status_code != 401 and response.status_code != 403
        return ok, f"HTTP {response.status_code}"
    return False, "provider-native check pending for this provider"


@router.post("/accounts/{account_id}/verify", response_model=None)
async def verify_account(request: Request, account_id: int) -> dict[str, Any] | JSONResponse:
    state = _state(request)
    async with state.session_factory() as session:
        account = await session.get(Account, account_id)
        if account is None:
            return JSONResponse({"detail": "not found"}, status_code=404)
    from json import loads  # noqa: PLC0415

    key_ref = loads(account.secret_refs).get("api_key")
    key = secrets.get_secret(key_ref) if key_ref else None
    if account.base_url_override and key:
        import httpx  # noqa: PLC0415

        try:
            async with httpx.AsyncClient(timeout=10) as client:
                response = await client.get(
                    f"{account.base_url_override.rstrip('/')}/models",
                    headers={"Authorization": f"Bearer {key}"},
                )
            ok = response.status_code < 500
            detail = f"HTTP {response.status_code}"
        except Exception as exc:  # noqa: BLE001
            ok, detail = False, str(exc)
    else:
        try:
            ok, detail = await _provider_check(account)
        except Exception as exc:  # noqa: BLE001
            ok, detail = False, str(exc)
        if not ok and detail == "provider-native check pending for this provider":
            async with state.session_factory() as session:
                row = await session.get(Account, account_id)
                if row is not None and row.state == "unverified":
                    pass  # keep unverified — pending is not a failure
            return {"ok": False, "detail": detail}
    async with state.session_factory() as session:
        account = await session.get(Account, account_id)
        if account is not None:
            account.state = "active" if ok else "unhealthy"
            await session.commit()
    return {"ok": ok, "detail": detail}


class PoolSet(BaseModel):
    entries: list[dict[str, Any]]


@router.get("/pools")
async def list_pools(request: Request) -> list[dict[str, Any]]:
    state = _state(request)
    async with state.session_factory() as session:
        entries = (
            await session.execute(select(PoolEntry).order_by(PoolEntry.group_name, PoolEntry.position))
        ).scalars().all()
        accounts = {a.id: a for a in (await session.execute(select(Account))).scalars().all()}
        groups: dict[str, dict[str, Any]] = {}
        for entry in entries:
            account = accounts.get(entry.account_id)
            groups.setdefault(entry.group_name, {"group_name": entry.group_name, "entries": [], "suggestions": []})
            groups[entry.group_name]["entries"].append(
                {
                    "account_id": entry.account_id,
                    "position": entry.position,
                    "preferred": entry.preferred,
                    "label": account.label if account else "?",
                    "provider": account.provider if account else "?",
                    "state": account.state if account else "?",
                }
            )
        result = list(groups.values())
        for group in result:
            if group["entries"]:
                provider = group["entries"][0]["provider"]
                ids = await catalog.known_model_ids(session, provider)
                group["suggestions"] = [
                    {"provider": provider, "model_id": model_id}
                    for model_id in sorted(ids)[:20]
                ]
    return result


@router.put("/pools/{group}", response_model=None)
async def set_pool(request: Request, group: str, body: PoolSet) -> dict[str, Any] | JSONResponse:
    import asyncio as _asyncio

    from sqlalchemy.exc import IntegrityError

    state = _state(request)
    last_error: Exception | None = None
    for attempt in range(6):
        try:
            async with state.session_factory() as session:
                old = (
                    await session.execute(select(PoolEntry).where(PoolEntry.group_name == group))
                ).scalars().all()
                for entry in old:
                    await session.delete(entry)
                for item in body.entries:
                    session.add(
                        PoolEntry(
                            group_name=group,
                            position=int(item.get("position", 1)),
                            account_id=int(item["account_id"]),
                            preferred=bool(item.get("preferred", int(item.get("position", 1)) == 1)),
                        )
                    )
                await audit(session, "dashboard", "pools.set", f"pool:{group}", json.dumps(body.entries))
                await session.commit()
            return {"group": group, "entries": len(body.entries)}
        except IntegrityError as exc:
            last_error = exc
            await _asyncio.sleep(0.05 * (attempt + 1))
    return JSONResponse({"detail": f"pool write conflict: {last_error}"}, status_code=409)


@router.delete("/pools/{group}", response_model=None)
async def delete_pool(request: Request, group: str) -> dict[str, Any] | JSONResponse:
    state = _state(request)
    async with state.session_factory() as session:
        old = (
            await session.execute(select(PoolEntry).where(PoolEntry.group_name == group))
        ).scalars().all()
        for entry in old:
            await session.delete(entry)
        await audit(session, "dashboard", "pools.remove", f"pool:{group}")
        await session.commit()
    return {"deleted": group}


@router.post("/pools/{group}/test")
async def test_pool(request: Request, group: str) -> dict[str, Any]:
    state = _state(request)
    results = []
    async with state.session_factory() as session:
        entries = await pool_router.resolve_pool(session, group)
        for entry in entries:
            account = await session.get(Account, entry.account_id)
            if account is None:
                results.append({"account_id": entry.account_id, "ok": False, "latency_ms": 0, "detail": "missing"})
                continue
            verify = await verify_account(request, account.id)
            if isinstance(verify, JSONResponse):
                results.append({"account_id": account.id, "ok": False, "latency_ms": 0, "detail": "verify failed"})
            else:
                results.append(
                    {"account_id": account.id, "ok": verify["ok"], "latency_ms": 0, "detail": verify["detail"]}
                )
    return {"results": results}


class CapIn(BaseModel):
    kind: str
    limit_value: int
    on_breach: str = "demote"


@router.get("/caps")
async def list_caps(request: Request) -> list[dict[str, Any]]:
    state = _state(request)
    async with state.session_factory() as session:
        caps = (await session.execute(select(AccountQuota))).scalars().all()
    return [
        {"account_id": c.account_id, "kind": c.kind, "limit_value": c.limit_value, "on_breach": c.on_breach}
        for c in caps
    ]


@router.put("/caps/{account_id}", response_model=None)
async def set_cap(request: Request, account_id: int, body: CapIn) -> dict[str, Any] | JSONResponse:
    state = _state(request)
    async with state.session_factory() as session:
        existing = (
            await session.execute(
                select(AccountQuota).where(
                    AccountQuota.account_id == account_id, AccountQuota.kind == body.kind
                )
            )
        ).scalars().first()
        if existing is not None:
            existing.limit_value = body.limit_value
            existing.on_breach = body.on_breach
        else:
            session.add(
                AccountQuota(
                    account_id=account_id, kind=body.kind, limit_value=body.limit_value, on_breach=body.on_breach
                )
            )
        await audit(session, "dashboard", "caps.set", f"account:{account_id}", body.model_dump_json())
        await session.commit()
    return {"ok": True}


@router.get("/usage")
async def usage(
    request: Request,
    group: str | None = None,
    account: int | None = None,
    aggregate: str = "day",
) -> dict[str, Any]:
    state = _state(request)
    async with state.session_factory() as session:
        query = select(UsageEvent).order_by(UsageEvent.ts)
        if group:
            query = query.where(UsageEvent.pool == group)
        if account:
            query = query.where(UsageEvent.account_id == account)
        events = (await session.execute(query)).scalars().all()
    buckets: dict[str, dict[str, int]] = {}
    totals = {"requests": 0, "tokens_in": 0, "tokens_out": 0, "cost_micros": 0, "failovers": 0}
    for event in events:
        key = event.ts[:10] if aggregate == "day" else event.ts[:7]
        bucket = buckets.setdefault(
            key, {"requests": 0, "tokens_in": 0, "tokens_out": 0, "cost_micros": 0, "failovers": 0}
        )
        for field in ("requests", "tokens_in", "tokens_out", "cost_micros", "failovers"):
            value = 1 if field == "requests" else 0
            if field == "failovers":
                value = max(0, event.attempt_count - 1)
            elif field == "tokens_in":
                value = event.tokens_in
            elif field == "tokens_out":
                value = event.tokens_out
            elif field == "cost_micros":
                value = event.cost_micros
            bucket[field] += value
            totals[field] += value
    return {"rows": [{"bucket": k, **v} for k, v in sorted(buckets.items())], "totals": totals}


@router.get("/usage/events")
async def usage_events(request: Request, limit: int = 50, offset: int = 0) -> dict[str, Any]:
    state = _state(request)
    async with state.session_factory() as session:
        accounts = {a.id: a.label for a in (await session.execute(select(Account))).scalars().all()}
        events = (
            await session.execute(
                select(UsageEvent).order_by(UsageEvent.id.desc()).limit(limit).offset(offset)
            )
        ).scalars().all()
    return {
        "rows": [
            {
                "ts": e.ts,
                "account_label": accounts.get(e.account_id, "?"),
                "pool": e.pool,
                "requested_model": e.requested_model,
                "status": e.status,
                "estimated": e.estimated,
                "attempt_count": e.attempt_count,
                "failover_chain": json.loads(e.failover_chain),
                "cost_micros": e.cost_micros,
                "latency_ms": e.latency_ms,
                "client_label": e.client_label,
            }
            for e in events
        ]
    }


@router.get("/notifications")
async def notifications(request: Request, unread: bool = False) -> list[dict[str, Any]]:
    state = _state(request)
    async with state.session_factory() as session:
        rows = await list_notifications(session, unread)
    return [
        {"id": n.id, "ts": n.ts, "kind": n.kind, "title": n.title, "detail": n.detail, "read": n.read}
        for n in rows
    ]


class ReadIn(BaseModel):
    ids: list[int]


@router.post("/notifications/read", response_model=None)
async def notifications_read(request: Request, body: ReadIn) -> dict[str, Any] | JSONResponse:
    state = _state(request)
    async with state.session_factory() as session:
        await mark_read(session, body.ids)
        await session.commit()
    return {"read": len(body.ids)}


@router.get("/settings")
async def get_settings(request: Request) -> dict[str, Any]:
    state = _state(request)
    return state.settings.__dict__ | {"proxy_token_hash": "***"}


class SettingsIn(BaseModel):
    model_config = {"extra": "allow"}


@router.patch("/settings")
async def patch_settings(request: Request, body: SettingsIn) -> dict[str, Any]:
    state = _state(request)
    async with state.session_factory() as session:
        for key, value in body.model_dump().items():
            if key == "proxy_token_hash":
                continue
            await set_setting(session, key, value)
        await session.commit()
    async with state.session_factory() as session:
        state.settings = await Settings.load(session)
    return {"ok": True, "settings": state.settings.__dict__ | {"proxy_token_hash": "***"}}


@router.post("/catalog/refresh")
async def refresh_catalog(request: Request) -> dict[str, Any]:
    state = _state(request)
    async with state.session_factory() as session:
        results = await catalog.refresh_all(session)
        await session.commit()
    return {"results": results}


@router.get("/catalog")
async def list_catalog(request: Request, status: str | None = None) -> list[dict[str, Any]]:
    state = _state(request)
    async with state.session_factory() as session:
        query = select(CatalogEntry).order_by(CatalogEntry.provider, CatalogEntry.model_id)
        if status:
            query = query.where(CatalogEntry.status == status)
        rows = (await session.execute(query)).scalars().all()
    return [
        {
            "provider": e.provider,
            "model_id": e.model_id,
            "display_name": e.display_name,
            "status": e.status,
            "price_in_micros": e.price_in_micros,
            "price_out_micros": e.price_out_micros,
        }
        for e in rows
    ]


CLIENT_SNIPPETS = [
    {
        "tool": "opencode",
        "config": (
            '{"provider": {"aiswap": {"npm": "@ai-sdk/openai-compatible", "options": '
            '{"baseURL": "http://127.0.0.1:8787/v1", "apiKey": "<proxy token>"}}}}'
        ),
    },
    {
        "tool": "claude-code",
        "config": "set ANTHROPIC_BASE_URL=http://127.0.0.1:8787\nset ANTHROPIC_AUTH_TOKEN=<proxy token>",
    },
    {
        "tool": "vscode-extensions (Cline/Roo/Continue)",
        "config": "Base URL: http://127.0.0.1:8787/v1 — API Key: <proxy token> — Provider: OpenAI Compatible",
    },
    {"tool": "generic-openai", "config": "OPENAI_BASE_URL=http://127.0.0.1:8787/v1  OPENAI_API_KEY=<proxy token>"},
]

CLIENT_LIMITATIONS = [
    {"app": "ChatGPT desktop (chat)", "status": "not supported", "note": "endpoint hard-wired"},
    {"app": "Claude Desktop (chat)", "status": "partial", "note": "chat model not swappable; MCP tool-calls later"},
    {"app": "Multica", "status": "native via its agents", "note": "agents point at the gateway like any client"},
    {"app": "Hermes", "status": "verify at build", "note": "expected OpenAI-compatible base_url"},
]


@router.get("/clients")
async def clients() -> dict[str, Any]:
    return {"snippets": CLIENT_SNIPPETS, "limitations": CLIENT_LIMITATIONS}


@router.post("/export")
async def export_data(request: Request) -> dict[str, Any]:
    state = _state(request)
    async with state.session_factory() as session:
        accounts = (await session.execute(select(Account))).scalars().all()
        pools = (await session.execute(select(PoolEntry))).scalars().all()
        caps = (await session.execute(select(AccountQuota))).scalars().all()
        data = {
            "accounts": [
                {"provider": a.provider, "label": a.label, "kind": a.kind, "state": a.state,
                 "secret_refs": {}, "base_url_override": a.base_url_override, "tos_ack": a.tos_ack}
                for a in accounts
            ],
            "pools": [
                {"group_name": p.group_name, "position": p.position, "account_label":
                    next(a.label for a in accounts if a.id == p.account_id), "preferred": p.preferred}
                for p in pools
            ],
            "caps": [
                {"account_label": next(a.label for a in accounts if a.id == c.account_id),
                 "kind": c.kind, "limit_value": c.limit_value, "on_breach": c.on_breach}
                for c in caps
            ],
            "note": "secrets excluded by design",
        }
    return data


@router.post("/import")
async def import_data(request: Request, body: dict[str, Any]) -> dict[str, Any]:
    state = _state(request)
    async with state.session_factory() as session:
        label_to_id: dict[str, int] = {}
        for item in body.get("accounts", []):
            account = Account(
                provider=item["provider"],
                label=item["label"],
                kind=item["kind"],
                state="unverified",
                secret_refs="{}",  # noqa: S106 — empty ref map, not a secret
                base_url_override=item.get("base_url_override"),
            )
            session.add(account)
            await session.flush()
            label_to_id[item["label"]] = account.id
        label_to_id_by_old: dict[str, int] = {}
        for item in body.get("accounts", []):
            label_to_id_by_old.setdefault(item["label"], label_to_id[item["label"]])
        for item in body.get("pools", []):
            session.add(
                PoolEntry(
                    group_name=item["group_name"], position=item["position"],
                    account_id=label_to_id.get(item.get("account_label"), 0),
                    preferred=item.get("preferred", False),
                )
            )
        for item in body.get("caps", []):
            session.add(
                AccountQuota(
                    account_id=label_to_id.get(item.get("account_label"), 0), kind=item["kind"],
                    limit_value=item["limit_value"], on_breach=item["on_breach"],
                )
            )
        await session.commit()
    return {"imported": True}
