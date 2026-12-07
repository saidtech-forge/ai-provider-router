"""Usage ledger: idempotent request rows, integer micro-USD cost math, cap checks (FR-011/012)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from aiswap.models import AccountQuota, UsageEvent

PER = 1_000_000  # prices are micro-USD per million tokens (so $0.12 per 1M tokens = 120_000)


class Prices:
    """Micro-USD per million tokens (None → unknown → 0)."""

    def __init__(
        self,
        tokens_in: int | None = 0,
        tokens_out: int | None = 0,
        cache_read: int | None = 0,
        cache_write: int | None = 0,
        assumed: bool = False,
    ) -> None:
        self.tokens_in = tokens_in or 0
        self.tokens_out = tokens_out or 0
        # No published cache price: charge cached tokens like normal input rather than as free.
        self.cache_read = self.tokens_in if cache_read is None else cache_read
        self.cache_write = self.tokens_in if cache_write is None else cache_write
        self.cache_write_1h = 2 * self.tokens_in  # Anthropic's hour-long cache write costs twice the input price
        # The model has no price of its own and the account's dearest known price stands in for it.
        self.assumed = assumed


def compute_cost_micros(
    prices: Prices,
    tokens_in: int,
    tokens_out: int,
    cache_read: int = 0,
    cache_write: int = 0,
    cache_write_1h: int = 0,
) -> int:
    """Exact Decimal math; micro-USD with half-up rounding only at the final sub-micro step.

    `tokens_in` is the whole input as providers report it, cached tokens included; those are charged
    at their own (cheaper read / dearer write) price instead of the normal input price. Of the writes,
    up to `cache_write_1h` tokens were written for an hour and cost more than the five-minute rest.
    """
    long_write = min(cache_write_1h, cache_write)
    uncached = max(0, tokens_in - cache_read - cache_write)
    total = (
        Decimal(uncached) * Decimal(prices.tokens_in)
        + Decimal(tokens_out) * Decimal(prices.tokens_out)
        + Decimal(cache_read) * Decimal(prices.cache_read)
        + Decimal(cache_write - long_write) * Decimal(prices.cache_write)
        + Decimal(long_write) * Decimal(prices.cache_write_1h)
    ) / Decimal(PER)
    return int(total.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


async def record_usage(
    session: AsyncSession,
    *,
    request_id: str,
    account_id: int,
    pool: str,
    requested_model: str,
    served_model: str,
    tokens_in: int,
    tokens_out: int,
    cost_micros: int,
    latency_ms: int,
    status: str,
    estimated: bool,
    attempt_count: int,
    failover_chain: list[str],
    client_label: str,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
) -> UsageEvent | None:
    """One final row per request id (idempotency guard); partial/failed rows also land here."""
    existing = await session.scalar(select(UsageEvent).where(UsageEvent.request_id == request_id))
    if existing is not None:
        return None
    event = UsageEvent(
        request_id=request_id,
        account_id=account_id,
        pool=pool,
        requested_model=requested_model,
        served_model=served_model,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cache_read_tokens=cache_read_tokens,
        cache_write_tokens=cache_write_tokens,
        cost_micros=cost_micros,
        latency_ms=latency_ms,
        status=status,
        estimated=estimated,
        attempt_count=attempt_count,
        failover_chain=json.dumps(failover_chain),
        client_label=client_label,
    )
    session.add(event)
    await session.flush()
    return event


async def _sum_cost(session: AsyncSession, account_id: int, since: str) -> int:
    row = await session.execute(
        select(func.coalesce(func.sum(UsageEvent.cost_micros), 0)).where(
            UsageEvent.account_id == account_id, UsageEvent.ts >= since
        )
    )
    return int(row.scalar_one())


CAP_KINDS = ("rpm", "daily_requests", "monthly_requests", "daily_usd", "monthly_usd")


async def _count_requests(session: AsyncSession, account_id: int, since: str) -> int:
    row = await session.execute(
        select(func.count()).select_from(UsageEvent).where(UsageEvent.account_id == account_id, UsageEvent.ts >= since)
    )
    return int(row.scalar_one())


def _window_start(kind: str, now: datetime) -> str:
    if kind == "rpm":
        return (now - timedelta(seconds=60)).isoformat()
    if kind.startswith("daily"):
        return now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat()


async def check_caps(session: AsyncSession, account_id: int) -> list[AccountQuota]:
    """Return breached quotas for the account (rpm over a 60s window; daily/monthly UTC)."""
    quotas = (await session.execute(select(AccountQuota).where(AccountQuota.account_id == account_id))).scalars().all()
    now = datetime.now(UTC)
    breached: list[AccountQuota] = []
    for quota in quotas:
        if quota.kind not in CAP_KINDS:
            continue
        since = _window_start(quota.kind, now)
        if quota.kind.endswith("_usd"):
            used = await _sum_cost(session, account_id, since)
        else:
            used = await _count_requests(session, account_id, since)
        if used >= quota.limit_value:
            breached.append(quota)
    return breached


async def monthly_spend_micros(session: AsyncSession, account_id: int) -> int:
    now = datetime.now(UTC)
    since = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat()
    return await _sum_cost(session, account_id, since)


async def usd_cap_headroom(session: AsyncSession, account_id: int) -> tuple[str, int] | None:
    """(kind, micro-USD left) of the tightest dollar cap in its current window; None when there is none."""
    quotas = (await session.execute(select(AccountQuota).where(AccountQuota.account_id == account_id))).scalars().all()
    now = datetime.now(UTC)
    tightest: tuple[str, int] | None = None
    for quota in quotas:
        if not quota.kind.endswith("_usd") or quota.kind not in CAP_KINDS:
            continue
        left = quota.limit_value - await _sum_cost(session, account_id, _window_start(quota.kind, now))
        if tightest is None or left < tightest[1]:
            tightest = (quota.kind, left)
    return tightest
