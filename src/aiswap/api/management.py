"""Management REST API for dashboard + CLI (contracts/management-api.md)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, field_validator
from sqlalchemy import delete, func, select
from sqlalchemy import text as sql_text

from aiswap import backup, catalog, chatgpt, groups, ledger, secrets
from aiswap import cooldown as cooldown_mod
from aiswap import engine as engine_mod
from aiswap import router as pool_router
from aiswap import subscriptions as subscriptions_mod
from aiswap.audit import audit
from aiswap.config import DEFAULTS, Settings, set_setting
from aiswap.models import (
    Account,
    AccountQuota,
    CatalogEntry,
    CatalogSync,
    Cooldown,
    Memory,
    ModelGroup,
    ModelGroupAlias,
    ModelGroupEntry,
    PoolEntry,
    UsageEvent,
)
from aiswap.notifier import list_notifications, mark_read
from aiswap.proxy.context import guard

router = APIRouter(prefix="/api", dependencies=[Depends(guard)])

OPENAI_COMPATIBLE = {"openrouter", "custom"}
OAUTH_SPIKE_STATUS = "ChatGPT sign-in available; Claude and Gemini plans are not routable (provider terms)"


def _state(request: Request) -> Any:
    return request.app.state.gateway


def _until_iso(remaining_s: int) -> str | None:
    """Wall-clock end of a rest period (UTC ISO), so the dashboard can show the date and time."""
    from datetime import UTC, datetime, timedelta  # noqa: PLC0415

    return (datetime.now(UTC) + timedelta(seconds=remaining_s)).isoformat(timespec="seconds") if remaining_s else None


def _account_view(account: Account, remaining: int = 0, cooldown_reason: str | None = None) -> dict[str, Any]:
    from aiswap import plan_usage  # noqa: PLC0415

    return {
        "plan_usage": plan_usage.view(account.id) if engine_mod.uses_claude_cli(account) else None,
        "cooldown_reason": cooldown_reason if remaining else None,
        "cooldown_until": _until_iso(remaining),
        "id": account.id,
        "provider": account.provider,
        "display_provider": catalog.display_provider(account),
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
            row.account_id: cooldown_mod.remaining_s(row.started_mono, row.duration_s) for row in cooldowns
        }
        reason_by_account = {row.account_id: row.reason for row in cooldowns}
        sync = (await session.execute(select(CatalogSync).order_by(CatalogSync.id.desc()).limit(1))).scalars().first()
    return {
        "version": "0.1.0",
        "proxy_up": True,
        "paused": state.settings.paused,
        "port": state.settings.port,
        "accounts": [
            _account_view(a, remaining_by_account.get(a.id, 0), reason_by_account.get(a.id)) for a in accounts
        ],
        "cooldowns": [
            {
                "account_id": c.account_id,
                "remaining_s": remaining_by_account.get(c.account_id, 0),
                "until": _until_iso(remaining_by_account.get(c.account_id, 0)),
                "reason": c.reason,
            }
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
            try:
                ok, detail = await _provider_check(account)
            except Exception as exc:  # noqa: BLE001
                ok, detail = False, str(exc)
            checks.append({"name": f"account:{account.label}", "ok": ok or detail == PENDING_CHECK, "detail": detail})
        syncs = (await session.execute(select(CatalogSync).order_by(CatalogSync.id.desc()).limit(200))).scalars().all()
        latest_by_key: dict[str, CatalogSync] = {}
        for sync in syncs:
            latest_by_key.setdefault(sync.provider, sync)
        refreshed = sum(1 for sync in latest_by_key.values() if sync.result == "ok")
        checks.append(
            {
                "name": "catalog",
                "ok": bool(latest_by_key) and refreshed == len(latest_by_key),
                "detail": f"{refreshed}/{len(latest_by_key)} accounts refreshed"
                if latest_by_key
                else "never refreshed",
            }
        )
    checks.append({"name": "oauth_subscriptions", "ok": True, "detail": OAUTH_SPIKE_STATUS})
    return {"checks": checks}


@router.get("/subscriptions")
async def subscriptions(request: Request) -> list[dict[str, Any]]:
    """Subscription logins found on this PC and what the gateway can do with each (no secrets)."""
    state = _state(request)
    async with state.session_factory() as session:
        providers = set(
            (await session.execute(select(Account.provider).where(Account.kind == "oauth_subscription")))
            .scalars()
            .all()
        )
    found = await asyncio.to_thread(subscriptions_mod.detect, providers)
    from aiswap import cli_watch  # noqa: PLC0415

    check = await cli_watch.last_check(state.session_factory)
    return [{**item.as_dict(), "check": check if item.id == "claude" and check else None} for item in found]


@router.post("/subscriptions/claude/check")
async def claude_check(request: Request) -> dict[str, Any]:
    """Run the plan-session self-test now (one small request on the cheapest model)."""
    from aiswap import cli_watch  # noqa: PLC0415

    state = _state(request)
    return await cli_watch.check(state.session_factory, state.settings, force=True)


class ClaudeConnectIn(BaseModel):
    acknowledge_terms: bool = False
    config_dir: str | None = None  # a second Claude account signed in with CLAUDE_CONFIG_DIR=<dir>
    oauth_token: str | None = None  # a long-lived profile token printed by `claude setup-token`
    label: str | None = None


def _token_fingerprint(token: str) -> str:
    import hashlib  # noqa: PLC0415

    return hashlib.sha256(token.encode()).hexdigest()[:16]


@router.post("/subscriptions/claude/connect", status_code=201, response_model=None)
async def claude_connect(request: Request, body: ClaudeConnectIn) -> dict[str, Any] | JSONResponse:
    """Add a Claude plan account served by the local `claude` CLI. Requires the owner's risk acknowledgement.

    Either the CLI's own sign-in (optionally in its own CLAUDE_CONFIG_DIR) or a saved `claude setup-token`
    profile token, which the gateway keeps in the OS credential store and hands only to the CLI.
    """
    if not body.acknowledge_terms:
        return JSONResponse(
            {"detail": "acknowledge_terms must be true: plan logins through a gateway are at your own risk"},
            status_code=422,
        )
    installed, _version = await asyncio.to_thread(subscriptions_mod._cli_version, "claude")
    if not installed:
        return JSONResponse(
            {"detail": "Claude Code is not installed: npm i -g @anthropic-ai/claude-code"}, status_code=422
        )
    token = (body.oauth_token or "").strip() or None
    plan: str | None = None
    if token:
        if not token.startswith("sk-ant-oat") or len(token) < 40:
            return JSONResponse({"detail": "that is not a token from `claude setup-token`"}, status_code=422)
        identity = {"token_fingerprint": _token_fingerprint(token)}
    else:
        logged_in, plan = subscriptions_mod.claude_login(body.config_dir)
        if not logged_in:
            hint = f"set CLAUDE_CONFIG_DIR={body.config_dir} and " if body.config_dir else ""
            return JSONResponse({"detail": f"not signed in: {hint}run `claude` and sign in"}, status_code=422)
        identity = {"claude_config_dir": body.config_dir} if body.config_dir else {}
    state = _state(request)
    async with state.session_factory() as session:
        existing = (await session.execute(select(Account).where(Account.provider == "claude-cli"))).scalars().all()
        for other in existing:
            refs = json.loads(other.secret_refs or "{}")
            same_token = token is not None and refs.get("token_fingerprint") == identity.get("token_fingerprint")
            same_login = (
                token is None and "token_fingerprint" not in refs and refs.get("claude_config_dir") == body.config_dir
            )
            if same_token or same_login:
                return JSONResponse({"detail": "this Claude login is already connected"}, status_code=409)
        taken = set((await session.execute(select(Account.label))).scalars().all())
        base = body.label or (f"claude-{plan}" if plan else "claude-token" if token else "claude-plan")
        label, number = base, 2
        while label in taken:
            label, number = f"{base}-{number}", number + 1
        account = Account(provider="claude-cli", label=label, kind="oauth_subscription", state="active", tos_ack=True)
        session.add(account)
        await session.flush()
        refs_out: dict[str, Any] = dict(identity)
        if plan:
            refs_out["plan"] = plan  # e.g. claude_max — the plan badge on usage views
        if token:
            refs_out["oauth_access"] = secrets.set_secret(account.id, "oauth_access", token)
        account.secret_refs = json.dumps(refs_out)
        await audit(session, "dashboard", "subscriptions.claude.connect", f"account:{account.id}", "terms acknowledged")
        await session.commit()
        try:
            await catalog.refresh_account(session, account)
            await session.commit()
        except Exception:  # noqa: BLE001 — usable now; the daily refresh fills the list
            await session.rollback()
        return _account_view(account)


class CodexConnectIn(BaseModel):
    label: str | None = None
    acknowledge_terms: bool = False


@router.post("/subscriptions/codex/connect", status_code=201, response_model=None)
async def codex_connect(request: Request, body: CodexConnectIn) -> dict[str, Any] | JSONResponse:
    """Add a ChatGPT plan account served by the local `codex` CLI in its own CODEX_HOME.

    The gateway holds no OpenAI credential: the CLI signs in and renews by itself in the folder
    this endpoint creates. Requires the owner's risk acknowledgement like the Claude flow.
    """
    from aiswap import codex_cli  # noqa: PLC0415

    if not body.acknowledge_terms:
        return JSONResponse(
            {"detail": "acknowledge_terms must be true: plan logins through a gateway are at your own risk"},
            status_code=422,
        )
    installed, _version = await asyncio.to_thread(subscriptions_mod._cli_version, "codex")
    if not installed:
        return JSONResponse({"detail": "Codex CLI is not installed: npm i -g @openai/codex"}, status_code=422)
    state = _state(request)
    async with state.session_factory() as session:
        existing = (await session.execute(select(Account).where(Account.provider == "codex"))).scalars().all()
        if existing:
            return JSONResponse(
                {"detail": "a codex account already exists; connect another ChatGPT login in a new home by hand"},
                status_code=409,
            )
        taken = set((await session.execute(select(Account.label))).scalars().all())
        base = body.label or "codex-plan"
        label, number = base, 2
        while label in taken:
            label, number = f"{base}-{number}", number + 1
        account = Account(provider="codex", label=label, kind="oauth_subscription", state="unverified", tos_ack=True)
        session.add(account)
        await session.flush()
        codex_cli.home_dir(account)  # create the account's own CODEX_HOME now
        await session.commit()
        logged_in, plan = await asyncio.to_thread(codex_cli.login_status, account)
        if logged_in:
            account.state = "active"
            await session.commit()
            try:
                await catalog.refresh_account(session, account)
                await session.commit()
            except Exception:  # noqa: BLE001 — usable now; the daily refresh fills the list
                await session.rollback()
            return _account_view(account)
        account.state = "unverified"
        account.disabled_reason = "sign in required in the account's CODEX_HOME"
        await session.commit()
        return JSONResponse(
            {
                "detail": codex_cli.login_hint(account),
                "account_id": account.id,
                "codex_home": codex_cli.home_dir(account),
            },
            status_code=202,
        )


class ChatGPTLoginIn(BaseModel):
    account_id: int | None = None  # set to renew an existing ChatGPT account

@router.post("/subscriptions/chatgpt/login", response_model=None)
async def chatgpt_login(request: Request, body: ChatGPTLoginIn) -> dict[str, Any] | JSONResponse:
    """Start a ChatGPT sign-in: OpenAI shows a code, the owner enters it, the gateway polls."""
    import httpx  # noqa: PLC0415

    state = _state(request)
    reauth = None
    async with state.session_factory() as session:
        if body.account_id is not None:
            account = await session.get(Account, body.account_id)
            if account is None or not engine_mod.uses_chatgpt(account):
                return JSONResponse({"detail": "not a ChatGPT account"}, status_code=404)
            reauth = chatgpt.reauth_info(account)
    try:
        attempt, url = await chatgpt.start_attempt(reauth)
    except (chatgpt.LoginError, httpx.HTTPError) as exc:
        return JSONResponse({"detail": str(exc)}, status_code=502)
    return {
        "attempt_id": attempt.id,
        "authorize_url": url,
        "user_code": attempt.user_code,
        "interval": attempt.interval,
    }


@router.get("/subscriptions/chatgpt/login/{attempt_id}", response_model=None)
async def chatgpt_login_status(request: Request, attempt_id: str) -> dict[str, Any] | JSONResponse:
    import httpx  # noqa: PLC0415

    attempt = chatgpt.ATTEMPTS.get(attempt_id)
    if attempt is None:
        return JSONResponse({"detail": "unknown or expired sign-in"}, status_code=404)
    await chatgpt.poll_attempt(attempt)
    if attempt.creds is not None:
        try:
            await chatgpt.complete_login(_state(request).session_factory, attempt, attempt.creds)
        except (chatgpt.LoginError, httpx.HTTPError) as exc:
            attempt.status, attempt.detail = "error", str(exc)
        attempt.creds = None
    return {"status": attempt.status, "detail": attempt.detail, "label": attempt.label}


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
        remaining_by_account = {c.account_id: cooldown_mod.remaining_s(c.started_mono, c.duration_s) for c in cooldowns}
        reason_by_account = {c.account_id: c.reason for c in cooldowns}
        accounts = (await session.execute(select(Account).order_by(Account.id))).scalars().all()
        quotas = (await session.execute(select(AccountQuota))).scalars().all()
        quotas_by_account: dict[int, list[dict[str, Any]]] = {}
        for quota in quotas:
            quotas_by_account.setdefault(quota.account_id, []).append(
                {"kind": quota.kind, "limit_value": quota.limit_value, "on_breach": quota.on_breach}
            )
        views = []
        for account in accounts:
            view = _account_view(account, remaining_by_account.get(account.id, 0), reason_by_account.get(account.id))
            view["quotas"] = quotas_by_account.get(account.id, [])
            views.append(view)
    return views


@router.get("/providers")
async def providers() -> list[dict[str, Any]]:
    """Providers the add-account form offers: native ones, OpenAI-compatible presets and a custom endpoint."""
    from aiswap.discovery import KNOWN_BASE_URLS, LOCAL_PROVIDERS  # noqa: PLC0415

    native = [{"id": p, "base_url": None, "local": False} for p in ("openai", "anthropic", "gemini")]
    presets = [
        {"id": p, "base_url": url, "local": p in LOCAL_PROVIDERS}
        for p, url in sorted(KNOWN_BASE_URLS.items())
        if url and p != "opencode-zen"
    ]
    return [*native, *presets, {"id": "custom", "base_url": None, "local": False}]


def endpoint_for(provider: str, base_url: str | None) -> tuple[str, str | None]:
    """The stored provider and base URL for what the owner typed: presets bring their own URL."""
    from aiswap.discovery import KNOWN_BASE_URLS  # noqa: PLC0415

    provider = {"google": "gemini"}.get(provider, provider)
    url = base_url or KNOWN_BASE_URLS.get(provider)
    if url and (provider in OPENAI_COMPATIBLE or KNOWN_BASE_URLS.get(provider)):
        provider = "openai"
    return provider, url.rstrip("/") if url else None


@router.post("/accounts", status_code=201, response_model=None)
async def add_account(request: Request, body: AccountIn) -> dict[str, Any] | JSONResponse:
    state = _state(request)
    async with state.session_factory() as session:
        exists = (await session.execute(select(Account).where(Account.label == body.label))).scalars().first()
        if exists is not None:
            return JSONResponse({"detail": f"label '{body.label}' already exists"}, status_code=409)
        if body.kind == "oauth_subscription":
            return JSONResponse(
                {"detail": "connect a subscription with POST /api/subscriptions/chatgpt/login"}, status_code=422
            )
        from aiswap.discovery import KNOWN_BASE_URLS, LOCAL_PROVIDERS  # noqa: PLC0415

        provider = {"google": "gemini"}.get(body.provider, body.provider)
        api_key = body.api_key or ("local" if provider in LOCAL_PROVIDERS else None)  # local servers ignore the key
        if not api_key:
            return JSONResponse({"detail": "api_key required"}, status_code=422)
        provider, base_url = endpoint_for(provider, body.base_url_override)
        if not base_url and (provider in OPENAI_COMPATIBLE or KNOWN_BASE_URLS.get(provider)):
            return JSONResponse({"detail": "base_url_override required for a custom endpoint"}, status_code=422)
        account = Account(provider=provider, label=body.label, kind="api_key", state="unverified")
        if base_url:
            account.base_url_override = base_url
        session.add(account)
        await session.flush()
        refs = secrets.refs_for(account.id, ["api_key"])
        account.secret_refs = refs
        secrets.set_secret(account.id, "api_key", api_key)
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
        if body.label and not await catalog.rename_account(session, account, body.label):
            return JSONResponse({"detail": f"label '{body.label}' already exists"}, status_code=409)
        if body.tos_ack is not None:
            account.tos_ack = body.tos_ack
        recheck = False
        if body.enabled is not None:
            if body.enabled:
                if account.kind == "oauth_subscription" and not account.tos_ack:
                    account.state = "unsupported"
                    account.disabled_reason = "terms acknowledgment required; login spike pending"
                elif account.state in {"disabled", "unsupported", "cooling", "quota_exhausted", "unhealthy"}:
                    # a disabled account may never have been verified: it has to pass a check again
                    recheck = account.state in {"disabled", "unsupported"}
                    account.state = "unverified" if recheck else "active"
                    account.disabled_reason = None
                    await pool_router.clear_pool_state(session, account.id)
            else:
                account.state = "disabled"
                account.disabled_reason = "disabled by owner"
        await audit(session, "dashboard", "accounts.edit", f"account:{account_id}", body.model_dump_json())
        await session.commit()
    if recheck:
        await verify_account_now(state.session_factory, account_id)
        async with state.session_factory() as session:
            account = await session.get(Account, account_id)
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
        if engine_mod.uses_chatgpt(account):
            await chatgpt.revoke(account)  # end the renewable session at OpenAI before the keys are wiped
        secrets.delete_account_secrets(account.secret_refs)
        entries = (await session.execute(select(PoolEntry).where(PoolEntry.account_id == account_id))).scalars().all()
        for entry in entries:
            await session.delete(entry)
        await session.delete(account)
        await audit(session, "dashboard", "accounts.remove", f"account:{account_id}", account.label)
        await session.commit()
    state.reuse.forget_account(account_id)
    return {"deleted": account_id}


PENDING_CHECK = "provider-native check pending for this provider"
NO_CREDENTIAL = "no credential stored"


async def _provider_check(account: Account) -> tuple[bool, str]:
    """Reachability check for any account; 401/403 means the credential was rejected."""
    import httpx  # noqa: PLC0415

    if engine_mod.uses_chatgpt(account):
        try:
            await chatgpt.access_token(account)  # renews if needed, and proves the sign-in still works
        except chatgpt.LoginRequired as exc:
            return False, f"sign in again ({exc})"
        except Exception as exc:  # noqa: BLE001 - a broken renewal is a failed check, not a crash
            return False, f"check failed ({type(exc).__name__})"
        return True, "ChatGPT plan sign-in renewed"

    if engine_mod.uses_claude_cli(account):
        from aiswap import claude_cli  # noqa: PLC0415

        if claude_cli.saved_token(account):
            return True, "profile token stored (checked by the CLI on the next request)"
        logged_in, _plan = subscriptions_mod.claude_login(claude_cli.config_dir(account))
        return logged_in, "claude CLI signed in" if logged_in else "run `claude` and sign in again"

    try:
        target = await catalog.listing_request(account)
    except Exception as exc:  # noqa: BLE001 — a login that cannot be renewed is a failed check
        return False, f"sign in again ({type(exc).__name__})"
    if target is None:
        return False, PENDING_CHECK
    url, headers = target
    if not headers:
        return False, NO_CREDENTIAL
    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.get(url, headers=headers)
    rejected = response.status_code in {401, 403}
    return response.status_code < 500 and not rejected, f"HTTP {response.status_code}"


async def verify_account_now(session_factory: Any, account_id: int) -> tuple[bool, str] | None:
    """Check an account against its provider and store the outcome: `active`, or `unhealthy` when the
    provider rejected it. None when there is no such account. An account is routed only once it is verified."""
    async with session_factory() as session:
        account = await session.get(Account, account_id)
    if account is None:
        return None
    try:
        ok, detail = await _provider_check(account)
    except Exception as exc:  # noqa: BLE001
        ok, detail = False, str(exc)
    if not ok and detail in {PENDING_CHECK, NO_CREDENTIAL}:
        return ok, detail  # nothing to check: the account stays as it is
    async with session_factory() as session:
        row = await session.get(Account, account_id)
        if row is not None and row.state not in {"disabled", "unsupported"}:  # a check never re-enables
            row.state = "active" if ok else "unhealthy"
            await session.commit()
    return ok, detail


@router.post("/accounts/{account_id}/verify", response_model=None)
async def verify_account(request: Request, account_id: int) -> dict[str, Any] | JSONResponse:
    outcome = await verify_account_now(_state(request).session_factory, account_id)
    if outcome is None:
        return JSONResponse({"detail": "not found"}, status_code=404)
    return {"ok": outcome[0], "detail": outcome[1]}


class PoolSet(BaseModel):
    entries: list[dict[str, Any]]


@router.get("/pools")
async def list_pools(request: Request) -> list[dict[str, Any]]:
    state = _state(request)
    async with state.session_factory() as session:
        entries = (
            (await session.execute(select(PoolEntry).order_by(PoolEntry.group_name, PoolEntry.position)))
            .scalars()
            .all()
        )
        accounts = {a.id: a for a in (await session.execute(select(Account))).scalars().all()}
        models = (await session.execute(select(CatalogEntry).where(CatalogEntry.status != "retired"))).scalars().all()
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
                    "display_provider": catalog.display_provider(account) if account else "?",
                    "catalog_key": catalog.catalog_key(account) if account else "?",
                    "state": account.state if account else "?",
                }
            )
    providers_by_model: dict[str, set[str]] = {}
    for model in models:
        providers_by_model.setdefault(model.model_id, set()).add(model.provider)
    result: list[dict[str, Any]] = []
    for group in groups.values():
        keys = {entry["catalog_key"] for entry in group["entries"]}
        suggestions: list[dict[str, Any]] = sorted(
            (
                {"model_id": model_id, "providers": sorted(providers)}
                for model_id, providers in providers_by_model.items()
                if model_id not in groups and providers & keys
            ),
            key=lambda suggestion: str(suggestion["model_id"]),
        )
        result.append({**group, "suggestions": suggestions[:50]})
    return result


@router.put("/pools/{group}", response_model=None)
async def set_pool(request: Request, group: str, body: PoolSet) -> dict[str, Any] | JSONResponse:
    import asyncio as _asyncio

    from sqlalchemy.exc import IntegrityError

    try:
        rows = [
            (
                int(item.get("position", index + 1)),
                int(item["account_id"]),
                bool(item.get("preferred", int(item.get("position", index + 1)) == 1)),
            )
            for index, item in enumerate(body.entries)
        ]
    except (KeyError, TypeError, ValueError):
        return JSONResponse({"detail": "entries need an integer account_id"}, status_code=422)
    state = _state(request)
    last_error: Exception | None = None
    for attempt in range(6):
        try:
            async with state.session_factory() as session:
                old = (await session.execute(select(PoolEntry).where(PoolEntry.group_name == group))).scalars().all()
                for entry in old:
                    await session.delete(entry)
                for position, account_id, preferred in rows:
                    session.add(
                        PoolEntry(group_name=group, position=position, account_id=account_id, preferred=preferred)
                    )
                await catalog.mark_mapped(session)
                await audit(session, "dashboard", "pools.set", f"pool:{group}", json.dumps(body.entries))
                await session.commit()
            return {"group": group, "entries": len(rows)}
        except IntegrityError as exc:
            last_error = exc
            await _asyncio.sleep(0.05 * (attempt + 1))
    return JSONResponse({"detail": f"pool write conflict: {last_error}"}, status_code=409)


class PoolFromModelIn(BaseModel):
    model_id: str


@router.post("/pools/from-model", status_code=201, response_model=None)
async def pool_from_model(request: Request, body: PoolFromModelIn) -> dict[str, Any] | JSONResponse:
    """Map a catalog model: one pool named after it, holding every account that lists it."""
    state = _state(request)
    async with state.session_factory() as session:
        listed_by = set(
            (
                await session.execute(
                    select(CatalogEntry.provider).where(
                        CatalogEntry.model_id == body.model_id, CatalogEntry.status != "retired"
                    )
                )
            )
            .scalars()
            .all()
        )
        if not listed_by:
            return JSONResponse({"detail": f"'{body.model_id}' is not in the catalog"}, status_code=404)
        exists = (
            (await session.execute(select(PoolEntry).where(PoolEntry.group_name == body.model_id))).scalars().first()
        )
        if exists is not None:
            return JSONResponse({"detail": f"pool '{body.model_id}' already exists"}, status_code=409)
        accounts = (
            (await session.execute(select(Account).where(Account.state.not_in(list(pool_router.SKIP_STATES)))))
            .scalars()
            .all()
        )
        eligible = [account for account in accounts if catalog.catalog_key(account) in listed_by]
        if not eligible:
            return JSONResponse({"detail": f"no enabled account lists '{body.model_id}'"}, status_code=409)
        for position, account in enumerate(eligible, start=1):
            session.add(
                PoolEntry(
                    group_name=body.model_id,
                    position=position,
                    account_id=account.id,
                    preferred=position == 1,
                )
            )
        await catalog.mark_mapped(session)
        await audit(session, "dashboard", "pools.from_model", f"pool:{body.model_id}", body.model_id)
        await session.commit()
    return {"group": body.model_id, "entries": len(eligible)}


@router.delete("/pools/{group}", response_model=None)
async def delete_pool(request: Request, group: str) -> dict[str, Any] | JSONResponse:
    state = _state(request)
    async with state.session_factory() as session:
        old = (await session.execute(select(PoolEntry).where(PoolEntry.group_name == group))).scalars().all()
        for entry in old:
            await session.delete(entry)
        await audit(session, "dashboard", "pools.remove", f"pool:{group}")
        await session.commit()
    return {"deleted": group}


async def check_pool(session_factory: Any, group: str) -> list[dict[str, Any]] | None:
    """Check every account that would serve `group`, in routing order; None when none lists it."""
    async with session_factory() as session:
        try:
            entries = await pool_router.resolve_pool(session, group)
        except pool_router.NoPoolError:
            return None
        accounts = [(entry.account_id, await session.get(Account, entry.account_id)) for entry in entries]
    results = []
    for account_id, account in accounts:
        outcome = await verify_account_now(session_factory, account_id)
        ok, detail = outcome or (False, "missing")
        label = account.label if account else f"account {account_id}"
        results.append({"account_id": account_id, "label": label, "ok": ok, "latency_ms": 0, "detail": detail})
    return results


@router.post("/pools/{group}/test", response_model=None)
async def test_pool(request: Request, group: str) -> dict[str, Any] | JSONResponse:
    results = await check_pool(_state(request).session_factory, group)
    if results is None:
        return JSONResponse({"detail": f"no enabled account lists '{group}'"}, status_code=404)
    return {"results": results}


CAP_KINDS = ledger.CAP_KINDS


class CapIn(BaseModel):
    kind: str
    limit_value: int
    on_breach: str = "demote"

    @field_validator("kind")
    @classmethod
    def _known_kind(cls, value: str) -> str:
        if value not in CAP_KINDS:
            raise ValueError(f"kind must be one of: {', '.join(CAP_KINDS)}")
        return value

    @field_validator("on_breach")
    @classmethod
    def _known_breach(cls, value: str) -> str:
        if value not in {"demote", "disable"}:
            raise ValueError("on_breach must be demote or disable")
        return value

    @field_validator("limit_value")
    @classmethod
    def _positive(cls, value: int) -> int:
        if value < 1:
            raise ValueError("limit_value must be at least 1")
        return value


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
            (
                await session.execute(
                    select(AccountQuota).where(AccountQuota.account_id == account_id, AccountQuota.kind == body.kind)
                )
            )
            .scalars()
            .first()
        )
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
        unpriced = await _unpriced_models(session, events)
    buckets: dict[str, dict[str, int]] = {}
    fields = ("requests", "tokens_in", "tokens_out", "cost_micros", "failovers", "reused")
    totals: dict[str, int] = dict.fromkeys(fields, 0)
    for event in events:
        key = event.ts[:10] if aggregate == "day" else event.ts[:7]
        bucket = buckets.setdefault(key, dict.fromkeys(fields, 0))
        for field in fields:
            value = 1 if field == "requests" else 0
            if field == "failovers":
                value = max(0, event.attempt_count - 1)
            elif field == "reused":
                value = int(event.status == "reused")
            elif field == "tokens_in":
                value = event.tokens_in
            elif field == "tokens_out":
                value = event.tokens_out
            elif field == "cost_micros":
                value = event.cost_micros
            bucket[field] += value
            totals[field] += value
    return {
        "rows": [{"bucket": k, **v} for k, v in sorted(buckets.items())],
        "totals": totals,
        "unpriced_models": unpriced,
    }


@router.get("/usage/limits")
async def usage_limits(request: Request) -> dict[str, Any]:
    """Per account: what it is (plan or API), what it used today/this month, and what remains.

    Plan accounts report the provider's own windows (Claude's five-hour and seven-day); API
    accounts report each configured cap with used and remaining. Requests and dollars are
    aggregated from the local ledger (UTC windows)."""
    from datetime import UTC, datetime, timedelta  # noqa: PLC0415

    from aiswap import balances, plan_usage  # noqa: PLC0415

    state = _state(request)
    async with state.session_factory() as session:
        accounts = (await session.execute(select(Account).order_by(Account.id))).scalars().all()
        quotas = (await session.execute(select(AccountQuota))).scalars().all()
        events = (await session.execute(select(UsageEvent.account_id, UsageEvent.ts, UsageEvent.cost_micros))).all()
    now = datetime.now(UTC)
    day_prefix, month_prefix = now.strftime("%Y-%m-%d"), now.strftime("%Y-%m")
    minute_start = (now - timedelta(seconds=60)).strftime("%Y-%m-%dT%H:%M")
    per: dict[int, dict[str, int]] = {}
    for account_id, ts, cost in events:
        bucket = per.setdefault(
            account_id,
            {"day_requests": 0, "month_requests": 0, "minute_requests": 0, "day_usd": 0, "month_usd": 0},
        )
        if ts.startswith(day_prefix):
            bucket["day_requests"] += 1
            bucket["day_usd"] += cost or 0
        if ts.startswith(month_prefix):
            bucket["month_requests"] += 1
            bucket["month_usd"] += cost or 0
        if ts >= minute_start:
            bucket["minute_requests"] += 1
    by_account: dict[int, list[AccountQuota]] = {}
    for quota in quotas:
        by_account.setdefault(quota.account_id, []).append(quota)
    out = []
    for account in accounts:
        used = per.get(account.id, {})
        plan = plan_usage.view(account.id) if account.provider == "claude-cli" else None
        refs = json.loads(account.secret_refs or "{}")
        plan_name = refs.get("plan")
        if account.provider == "claude-cli" and not plan_name:  # connected before plans were stored
            config_dir = refs.get("claude_config_dir")
            logged_in, plan_type = await asyncio.to_thread(subscriptions_mod.claude_login, config_dir)
            if plan_type:
                plan_name = plan_type
                refs["plan"] = plan_type
                account.secret_refs = json.dumps(refs)
        caps = []
        for quota in by_account.get(account.id, []):
            used_value = {
                "rpm": used.get("minute_requests", 0),
                "daily_requests": used.get("day_requests", 0),
                "monthly_requests": used.get("month_requests", 0),
                "daily_usd": used.get("day_usd", 0),
                "monthly_usd": used.get("month_usd", 0),
            }.get(quota.kind, 0)
            caps.append(
                {
                    "kind": quota.kind,
                    "limit": quota.limit_value,
                    "used": used_value,
                    "remaining": max(0, quota.limit_value - used_value),
                }
            )
        windows = None
        if plan is not None and plan.get("windows"):
            windows = [
                {
                    "name": name,
                    "used_pct": round(float(window.get("utilization") or 0) * 100, 1),
                    "remaining_pct": round(100 - float(window.get("utilization") or 0) * 100, 1),
                    "resets_at": window.get("resets_at"),
                    "status": window.get("status"),
                }
                for name, window in plan["windows"].items()
            ]
        provider_balance = None
        if account.kind == "api_key":
            from aiswap import secrets  # noqa: PLC0415

            refs = json.loads(account.secret_refs or "{}")
            api_key = secrets.get_secret(refs["api_key"]) if refs.get("api_key") else None
            if api_key:
                provider_balance = await balances.fetch(account, api_key)
        provider_exhausted = account.state == "quota_exhausted" or (
            account.disabled_reason or ""
        ).lower().startswith(("billing", "balance", "insufficient"))
        out.append(
            {
                "account_id": account.id,
                "label": account.label,
                "provider": account.provider,
                "kind": account.kind,
                "state": account.state,
                "plan": plan_name,
                "disabled_reason": account.disabled_reason,
                "today": {"requests": used.get("day_requests", 0), "cost_micros": used.get("day_usd", 0)},
                "month": {"requests": used.get("month_requests", 0), "cost_micros": used.get("month_usd", 0)},
                "plan_windows": windows,
                "plan_windows_at": (plan or {}).get("at"),
                "caps": caps,
                "provider_balance": provider_balance,
                "provider_exhausted": provider_exhausted,
            }
        )
    return {"accounts": out}


async def _unpriced_models(session: Any, events: list[UsageEvent]) -> list[str]:
    """Models that served requests but have no known price, so their cost shows as $0 without being measured."""
    accounts = {a.id: a for a in (await session.execute(select(Account))).scalars().all()}
    prices = {
        (e.provider, e.model_id): e.price_in_micros is not None
        for e in (await session.execute(select(CatalogEntry))).scalars().all()
    }
    missing: set[str] = set()
    for account_id, served in {(e.account_id, e.served_model) for e in events}:
        account = accounts.get(account_id)
        if account is None or account.kind == "oauth_subscription":
            continue  # a subscription is a flat plan: there is no per-token price to be missing
        model_id = served.split("/", 1)[-1] if served.startswith(f"{account.provider}/") else served
        if not prices.get((catalog.catalog_key(account), model_id), False):
            missing.add(model_id)
    return sorted(missing)


@router.get("/usage/events")
async def usage_events(request: Request, limit: int = 50, offset: int = 0) -> dict[str, Any]:
    state = _state(request)
    async with state.session_factory() as session:
        accounts = {a.id: a.label for a in (await session.execute(select(Account))).scalars().all()}
        events = (
            (await session.execute(select(UsageEvent).order_by(UsageEvent.id.desc()).limit(limit).offset(offset)))
            .scalars()
            .all()
        )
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
        {"id": n.id, "ts": n.ts, "kind": n.kind, "title": n.title, "detail": n.detail, "read": n.read} for n in rows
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


def _settings_view(settings: Settings) -> dict[str, Any]:
    return {
        "port": settings.port,
        "locale": settings.locale,
        "retention_days": settings.retention_days,
        "chain_depth": settings.chain_depth,
        "timeouts": {
            "connect_s": settings.timeout_connect_s,
            "first_byte_s": settings.timeout_first_byte_s,
            "idle_s": settings.timeout_idle_s,
        },
        "cooldown_default_s": settings.cooldown_default_s,
        "refresh_schedule_hours": settings.refresh_schedule_hours,
        "plan_web_tools": settings.plan_web_tools,
        "cache_ttl_1h": settings.cache_ttl_1h,
        "reuse_minutes": settings.reuse_minutes,
        "small_model": settings.small_model,
        "optimizer_enabled": settings.optimizer_enabled,
        "memory_enabled": settings.memory_enabled,
        "memory_extraction": settings.memory_extraction,
        "memory_embedding": settings.memory_embedding,
        "memory_retention_days": settings.memory_retention_days,
    }


@router.get("/settings")
async def get_settings(request: Request) -> dict[str, Any]:
    return _settings_view(_state(request).settings)


class SettingsIn(BaseModel):
    model_config = {"extra": "allow"}


@router.patch("/settings", response_model=None)
async def patch_settings(request: Request, body: SettingsIn) -> dict[str, Any] | JSONResponse:
    state = _state(request)
    payload = body.model_dump(exclude_unset=True)
    timeouts = payload.pop("timeouts", None) or {}
    values = {
        **payload,
        "timeout_connect_s": timeouts.get("connect_s"),
        "timeout_first_byte_s": timeouts.get("first_byte_s"),
        "timeout_idle_s": timeouts.get("idle_s"),
    }
    async with state.session_factory() as session:
        for key, value in values.items():
            if value is None or key == "proxy_token_hash":
                continue
            if key not in DEFAULTS:
                return JSONResponse({"detail": f"unknown setting: {key}"}, status_code=422)
            try:
                await set_setting(session, key, value)
            except (TypeError, ValueError):
                return JSONResponse({"detail": f"invalid value for {key}"}, status_code=422)
        await session.commit()
        state.settings = await Settings.load(session)
    return _settings_view(state.settings)


@router.get("/memory")
async def list_memory(request: Request, q: str | None = None) -> dict[str, Any]:
    """The local memory store: counts per scope, and a search (or the newest entries)."""
    from aiswap import memory as memory_mod  # noqa: PLC0415

    state = _state(request)
    async with state.session_factory() as session:
        counts = await memory_mod.count(session)
        if q:
            found = await memory_mod.search(session, q, "all", "")  # every scope and subject
            rows = found
        else:
            result = await session.execute(
                select(Memory).order_by(Memory.last_used_at.desc()).limit(50)
            )
            rows = [
                {
                    "id": m.id,
                    "scope": m.scope,
                    "subject": m.subject,
                    "content": m.content,
                    "last_used_at": m.last_used_at,
                }
                for m in result.scalars().all()
            ]
    return {"counts": counts, "memories": rows}


@router.delete("/memory", response_model=None)
async def forget_memory(request: Request, q: str | None = None) -> dict[str, Any]:
    """Forget matching memories (q) or clear the store entirely."""
    from aiswap import memory as memory_mod  # noqa: PLC0415

    state = _state(request)
    async with state.session_factory() as session:
        if q:
            removed = await memory_mod.forget(session, q, "all", "")
        else:
            removed = int((await session.execute(sql_text("SELECT COUNT(*) FROM memories"))).scalar() or 0)
            await session.execute(sql_text("DELETE FROM memories"))
            await session.execute(sql_text("DELETE FROM memory_links"))
            await session.execute(sql_text("DELETE FROM memories_fts"))
        await audit(session, "dashboard", "memory.forget", f"q={q or 'all'}", f"removed {removed}")
        await session.commit()
    return {"removed": removed}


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
            "context_window": e.context_window,
            "max_output": e.max_output,
            "capabilities": json.loads(e.capabilities or "[]"),
            "description": e.description,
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
    return {
        "snippets": CLIENT_SNIPPETS,
        "limitations": CLIENT_LIMITATIONS,
        "automatic": ["opencode", "continue", "claude-code"],
        "manual": ["vscode"],
    }


class ConfigureIn(BaseModel):
    project: str | None = None  # Claude Code is configured per project folder
    small_model: str = "auto"


AUTO_TOOLS = {"opencode", "continue", "claude-code", "all"}


async def _configure_inputs(session: Any) -> tuple[list[str], Any]:
    from aiswap import configure as configure_mod  # noqa: PLC0415
    from aiswap import sidemodel  # noqa: PLC0415
    from aiswap.config import Settings  # noqa: PLC0415

    models = [model_id for model_id, _display in await catalog.routable_models(session)]
    main = configure_mod.opencode_main_model()
    side = await sidemodel.pick(session, (await Settings.load(session)).small_model, main)
    return models, side


@router.post("/configure/{tool}", response_model=None)
async def configure_tool(request: Request, tool: str, body: ConfigureIn) -> dict[str, Any] | JSONResponse:
    """Write a tool's config for the gateway (a backup is taken first); Claude Code takes a project folder."""
    import asyncio  # noqa: PLC0415

    from aiswap import configure as configure_mod  # noqa: PLC0415

    if tool not in AUTO_TOOLS:
        return JSONResponse({"detail": f"not an automatic tool: {tool}"}, status_code=422)
    if tool == "claude-code" and not body.project:
        return JSONResponse({"detail": "Claude Code needs the project folder to configure"}, status_code=422)
    state = _state(request)
    async with state.session_factory() as session:
        models, side = await _configure_inputs(session)
    def run() -> str:
        if tool == "all":
            results = [
                configure_mod.HANDLERS[name](models, side)
                for name in configure_mod.SAFE_ALL
            ]
            results.append(configure_mod.configure_vscode(models, side))
            return " | ".join(results)
        if tool == "claude-code":
            folder = Path(body.project or "").expanduser()
            return configure_mod.configure_claude_code(models, folder, None, side)
        handler = configure_mod.HANDLERS[tool]
        return handler(models, side)

    try:
        detail = await asyncio.to_thread(run)
    except Exception as exc:  # noqa: BLE001 - a file the gateway cannot write is reported, not fatal
        return JSONResponse({"detail": f"{type(exc).__name__}: {exc}"}, status_code=500)
    async with state.session_factory() as session:
        await audit(session, "dashboard", "configure.apply", f"tool:{tool}", body.project or "")
        await session.commit()
    return {"ok": True, "detail": detail}


@router.delete("/configure/{tool}", response_model=None)
async def configure_rollback(request: Request, tool: str, project: str | None = None) -> dict[str, Any] | JSONResponse:
    """Put a tool's own config back the way it was (from the backup the apply step took)."""
    import asyncio  # noqa: PLC0415

    from aiswap import configure as configure_mod  # noqa: PLC0415

    if tool not in AUTO_TOOLS:
        return JSONResponse({"detail": f"not an automatic tool: {tool}"}, status_code=422)
    if tool == "claude-code" and not project:
        return JSONResponse({"detail": "Claude Code needs the project folder to restore"}, status_code=422)
    state = _state(request)
    def run() -> str:
        if tool == "all":
            return " | ".join(configure_mod.ROLLBACKS[name]() for name in configure_mod.SAFE_ALL)
        if tool == "claude-code":
            return configure_mod.rollback_claude_code(Path(project or "").expanduser())
        return configure_mod.ROLLBACKS[tool]()

    try:
        detail = await asyncio.to_thread(run)
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"detail": f"{type(exc).__name__}: {exc}"}, status_code=500)
    async with state.session_factory() as session:
        await audit(session, "dashboard", "configure.rollback", f"tool:{tool}", project or "")
        await session.commit()
    return {"ok": True, "detail": detail}


@router.post("/export")
async def export_data(request: Request) -> dict[str, Any]:
    async with _state(request).session_factory() as session:
        return await backup.export_config(session)


@router.post("/import", response_model=None)
async def import_data(request: Request, body: dict[str, Any]) -> dict[str, Any] | JSONResponse:
    async with _state(request).session_factory() as session:
        try:
            await backup.import_config(session, body)
        except ValueError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=422)
        await audit(session, "dashboard", "config.import", "config")
        await session.commit()
    return {"imported": True}


class GroupEntryIn(BaseModel):
    account_id: int
    model_id: str


class GroupIn(BaseModel):
    name: str
    aliases: list[str] = []
    entries: list[GroupEntryIn] = []


@router.get("/groups")
async def list_groups(request: Request) -> list[dict[str, Any]]:
    async with _state(request).session_factory() as session:
        labels = {a.id: a.label for a in (await session.execute(select(Account))).scalars().all()}
        aliases = await groups.aliases_of(session)
        found = []
        for group in (await session.execute(select(ModelGroup).order_by(ModelGroup.name))).scalars().all():
            rows = await groups.entries_of(session, group.name)
            found.append(groups.view(group.name, aliases.get(group.name, []), rows, labels))
    return found


@router.put("/groups", response_model=None)
async def set_group(request: Request, body: GroupIn) -> dict[str, Any] | JSONResponse:
    """Create or replace a model group: the explicit order, each account's own model name, its aliases."""
    async with _state(request).session_factory() as session:
        ok, error = await groups.apply(
            session, body.name, body.aliases, [(entry.account_id, entry.model_id) for entry in body.entries]
        )
        if not ok:
            status = 409 if error.startswith("already served") else 422
            return JSONResponse({"detail": error}, status_code=status)
        await audit(session, "dashboard", "groups.set", f"group:{body.name}", f"{len(body.entries)} entries")
        await session.commit()
        labels = {a.id: a.label for a in (await session.execute(select(Account))).scalars().all()}
        rows = await groups.entries_of(session, body.name.strip())
    return groups.view(body.name.strip(), body.aliases, rows, labels)


@router.delete("/groups/{name}", response_model=None)
async def delete_group(request: Request, name: str) -> dict[str, Any] | JSONResponse:
    async with _state(request).session_factory() as session:
        if not await groups.exists(session, name):
            return JSONResponse({"detail": "not found"}, status_code=404)
        await session.execute(delete(ModelGroupAlias).where(ModelGroupAlias.group_name == name))
        await session.execute(delete(ModelGroupEntry).where(ModelGroupEntry.group_name == name))
        await session.execute(delete(ModelGroup).where(ModelGroup.name == name))
        await audit(session, "dashboard", "groups.remove", f"group:{name}")
        await session.commit()
    return {"deleted": name}


@router.get("/groups/suggestions")
async def group_suggestions(request: Request) -> list[dict[str, Any]]:
    """Names that differ only by vendor prefix or separators, on two or more accounts (owner approves)."""
    async with _state(request).session_factory() as session:
        return await groups.suggestions(session)
