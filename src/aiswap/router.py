"""Pool routing: ordered eligible accounts, race-safe cooldowns, cap-breach actions (US1/US2)."""

from __future__ import annotations

import time

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from aiswap import cooldown as cooldown_mod
from aiswap import ledger
from aiswap.catalog import catalog_key
from aiswap.config import Settings
from aiswap.models import (
    Account,
    AccountQuota,
    CatalogEntry,
    Cooldown,
    ModelGroup,
    ModelGroupAlias,
    ModelGroupEntry,
    PoolEntry,
)
from aiswap.notifier import cap_notification, notify, swap_notification

# An account that was never verified is not routed until it is: a key found on the PC or typed in may be
# anything, and trying it costs a failed attempt on every chain that reaches it.
SKIP_STATES = {"unverified", "disabled", "quota_exhausted", "token_expired", "unsupported"}


class NoPoolError(Exception):
    def __init__(self, model: str) -> None:
        self.model = model
        super().__init__(f"no enabled account lists model: {model}")


class ChainExhaustedError(Exception):
    def __init__(self, chain: list[str], reasons: list[str]) -> None:
        self.chain = chain
        self.reasons = reasons
        super().__init__(f"all accounts failed: {chain}")


async def expire_cooldowns(session: AsyncSession, now_mono: float | None = None) -> None:
    now = time.monotonic() if now_mono is None else now_mono
    rows = (await session.execute(select(Cooldown))).scalars().all()
    for row in rows:
        if cooldown_mod.is_expired(row.started_mono, row.duration_s, now):
            await session.delete(row)
            account = await session.get(Account, row.account_id)
            if account is not None and account.state == "cooling":
                account.state = "active"


class RouteEntry:
    """One step of a chain: an account, the name it serves, and whether the owner pinned the order."""

    def __init__(self, account_id: int, group_name: str, model_id: str | None = None, position: int = 0) -> None:
        self.account_id = account_id
        self.group_name = group_name
        self.model_id = model_id  # what this account calls the model (model groups)
        self.position = position

    @classmethod
    def from_pool(cls, entry: PoolEntry) -> RouteEntry:
        return cls(entry.account_id, entry.group_name, None, entry.position)


def group_name_for(text: str) -> str:
    """Fold a provider's own spelling to one key: vendor/name, dots and underscores become dashes."""
    value = text.strip().lower()
    value = value.split("/")[-1]
    value = value.replace(".", "-").replace("_", "-").replace(":", "-")
    while "--" in value:
        value = value.replace("--", "-")
    return value.strip("-")


async def model_group(session: AsyncSession, requested: str) -> str | None:
    """The group that serves `requested`, by its name or any alias."""
    if (await session.execute(select(ModelGroup.name).where(ModelGroup.name == requested))).first() is not None:
        return requested
    row = await session.get(ModelGroupAlias, requested)
    return row.group_name if row is not None else None


async def group_entries(session: AsyncSession, group: str) -> list[RouteEntry]:
    rows = (
        await session.execute(
            select(ModelGroupEntry)
            .where(ModelGroupEntry.group_name == group)
            .order_by(ModelGroupEntry.position)
        )
    ).scalars().all()
    return [RouteEntry(row.account_id, group, row.model_id, row.position) for row in rows]


async def resolve_pool(session: AsyncSession, model: str) -> list[RouteEntry]:
    """A model group first (it may replace a pin), then the pinned pool, then every account that lists it."""
    group = await model_group(session, model)
    if group is not None:
        entries = await group_entries(session, group)
        if entries:
            return entries
    pinned = (
        await session.execute(
            select(PoolEntry).where(PoolEntry.group_name == model).order_by(PoolEntry.position)
        )
    ).scalars().all()
    if pinned:
        return [RouteEntry.from_pool(entry) for entry in pinned]
    automatic = await auto_pool(session, model)
    if not automatic:
        raise NoPoolError(model)
    return [RouteEntry.from_pool(entry) for entry in automatic]


LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def _cost_rank(account: Account, price_in: int | None) -> tuple[int, int, int]:
    """Owner's rule: free and flat-rate first (plan logins, servers on this PC), then pay-per-token accounts
    cheapest-first for this model, unknown prices last; ties keep the account order."""
    from urllib.parse import urlparse  # noqa: PLC0415

    from aiswap import plan_usage  # noqa: PLC0415

    flat = account.kind == "oauth_subscription" or urlparse(account.base_url_override or "").hostname in LOCAL_HOSTS
    if flat:
        # Among flat accounts, the one with the most plan room left goes first (spreads load across plans).
        return (0, int(plan_usage.utilization(account.id) * 1000), account.id)
    if price_in is None:
        return (2, 0, account.id)
    return (1, price_in, account.id)


async def auto_pool(session: AsyncSession, model: str) -> list[PoolEntry]:
    """Accounts whose catalogue lists the model, cheapest-to-use first (see _cost_rank).

    An account with no catalogue rows (its provider offers no model listing, or it has not
    been refreshed yet) cannot be ruled out, so it stays eligible: a wrong guess costs one
    failed attempt and the chain moves on.
    """
    accounts = (
        await session.execute(
            select(Account).where(Account.state.not_in(list(SKIP_STATES))).order_by(Account.id)
        )
    ).scalars().all()
    rows = (
        await session.execute(
            select(CatalogEntry.provider, CatalogEntry.model_id, CatalogEntry.status, CatalogEntry.price_in_micros)
        )
    ).all()
    listed: dict[str, set[str]] = {}
    price: dict[str, int | None] = {}
    for provider, model_id, status, price_in in rows:
        models = listed.setdefault(provider, set())
        if status != "retired":
            models.add(model_id)
            if model_id == model:
                price[provider] = price_in
    eligible: list[Account] = []
    for account in accounts:
        catalogue = listed.get(catalog_key(account))
        if catalogue is None or model in catalogue:
            eligible.append(account)
    eligible.sort(key=lambda account: _cost_rank(account, price.get(catalog_key(account))))
    return [
        PoolEntry(group_name=model, position=index, account_id=account.id, preferred=index == 1)
        for index, account in enumerate(eligible, start=1)
    ]


async def cool_account(
    session: AsyncSession,
    account: Account,
    provider: str,
    headers: dict[str, str],
    default_s: int,
    reason: str,
    now_mono: float | None = None,
    minimum_s: int = 0,
) -> int:
    duration, source = cooldown_mod.cooldown_from_headers(provider, headers, default_s)
    duration = max(duration, minimum_s)
    started = time.monotonic() if now_mono is None else now_mono
    await session.merge(
        Cooldown(
            account_id=account.id,
            duration_s=duration,
            started_mono=started,
            reason=reason,
            header_source=source,
        )
    )
    if account.state in {"active", "unhealthy"}:
        account.state = "cooling"
    await session.flush()
    return duration


async def _cooldown_remaining(session: AsyncSession, account_id: int, now_mono: float | None) -> int:
    row = await session.get(Cooldown, account_id)
    if row is None:
        return 0
    return cooldown_mod.remaining_s(row.started_mono, row.duration_s, now_mono)


async def waits_for_verification(session: AsyncSession, entries: list[RouteEntry]) -> bool:
    """True when waiting will not help: an account here needs a check and none can come back on its own."""
    accounts = [await session.get(Account, entry.account_id) for entry in entries]
    # an account disabled by a cap returns when the cap's window rolls over (recover_capped)
    states = {
        "capped" if (account.disabled_reason or "").endswith(" cap reached") else account.state
        for account in accounts
        if account is not None
    }
    return "unverified" in states and states <= {"unverified", "disabled", "unsupported", "token_expired"}


async def pick_account(
    session: AsyncSession,
    entries: list[RouteEntry],
    tried_ids: set[int],
    settings: Settings,
    now_mono: float | None = None,
) -> Account | None:
    """First eligible, untried account in pool order; None when the chain is done."""
    for entry in entries:
        if entry.account_id in tried_ids:
            continue
        account = await session.get(Account, entry.account_id)
        if account is None or account.state in SKIP_STATES:
            continue
        if account.state == "cooling" and await _cooldown_remaining(
            session, account.id, now_mono
        ) > 0:
            continue
        breached = await ledger.check_caps(session, account.id)
        if breached:
            for quota in breached:
                await _apply_breach(session, account, quota)
            continue
        return account
    return None


async def _apply_breach(session: AsyncSession, account: Account, quota: AccountQuota) -> None:
    if quota.on_breach == "disable":
        account.state = "disabled"
        account.disabled_reason = f"{quota.kind} cap reached"
        await cap_notification(session, account.label, quota.kind, "disable")
    else:
        account.state = "quota_exhausted"
        await cap_notification(session, account.label, quota.kind, "demote")
        entries = (
            await session.execute(select(PoolEntry).where(PoolEntry.account_id == account.id))
        ).scalars().all()
        for entry in entries:
            group_entries = (
                await session.execute(
                    select(PoolEntry)
                    .where(PoolEntry.group_name == entry.group_name)
                    .order_by(PoolEntry.position)
                )
            ).scalars().all()
            others = [e for e in group_entries if e.id != entry.id]
            for index, other in enumerate(others, start=1):
                other.position = index
                session.add(other)
            entry.position = len(others) + 1
            session.add(entry)


def _human(seconds: int) -> str:
    if seconds >= 86400:
        return f"{seconds // 86400} d {seconds % 86400 // 3600} h"
    if seconds >= 3600:
        return f"{seconds // 3600} h {seconds % 3600 // 60} min"
    return f"{max(1, seconds // 60)} min"


def _until(seconds: int) -> str:
    from datetime import datetime, timedelta  # noqa: PLC0415

    return (datetime.now().astimezone() + timedelta(seconds=seconds)).strftime("%b %d %H:%M")


async def record_failure(
    session: AsyncSession,
    account: Account,
    provider: str,
    headers: dict[str, str],
    settings: Settings,
    reason: str,
) -> int:
    """Cool the account for account-level failures. Request-specific errors (unknown model,
    bad request) say nothing about the account, so it stays available for other requests."""
    if reason.startswith("error:"):
        return 0
    if reason != "quota":
        return await cool_account(
            session, account, provider, headers, settings.cooldown_default_s, reason
        )
    duration = await cool_account(
        session, account, provider, headers, cooldown_mod.BILLING_COOLDOWN_S, reason,
        minimum_s=cooldown_mod.BILLING_COOLDOWN_S,
    )
    await notify(
        session,
        "system",
        f"{account.label}: limit reached",
        f"The provider says this account used up its balance or plan limit. It rests {_human(duration)} "
        f"(until about {_until(duration)}), then the next request tries it again. It returns by itself.",
    )
    return duration


async def emit_swap(
    session: AsyncSession, pool: str, previous_label: str | None, next_label: str, reason: str
) -> None:
    if previous_label is None or previous_label == next_label:
        return
    await swap_notification(session, previous_label, next_label, reason, pool)


async def recover_capped(session: AsyncSession) -> list[str]:
    """Return accounts to service once their cap window has rolled over (new minute/day/month)."""
    accounts = (
        await session.execute(
            select(Account).where(
                (Account.state == "quota_exhausted")
                | ((Account.state == "disabled") & Account.disabled_reason.like("% cap reached"))
            )
        )
    ).scalars().all()
    back: list[str] = []
    for account in accounts:
        if await ledger.check_caps(session, account.id):
            continue
        account.state = "active"
        account.disabled_reason = None
        back.append(account.label)
        await notify(session, "system", f"{account.label}: back in service", "Its usage cap window reset.")
    return back


async def clear_pool_state(session: AsyncSession, account_id: int) -> None:
    await session.execute(delete(Cooldown).where(Cooldown.account_id == account_id))
    account = await session.get(Account, account_id)
    if account is not None and account.state in {"cooling", "unhealthy", "quota_exhausted"}:
        account.state = "active"
