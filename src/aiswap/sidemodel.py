"""The model side tasks run on (titles, summaries, quick checks): never the main model by accident."""

from __future__ import annotations

from urllib.parse import urlparse

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from aiswap import catalog
from aiswap.models import Account, CatalogEntry, PoolEntry
from aiswap.router import LOCAL_HOSTS, SKIP_STATES

PLAN, LOCAL, PAID = 0, 1, 2


def family(model_id: str) -> str:
    """'claude-haiku-4-5' → 'claude'; 'aiswap/glm-5.3' → 'glm'."""
    return model_id.rsplit("/", 1)[-1].split("@")[0].split("-")[0].lower()


def _account_class(account: Account) -> int:
    if account.kind == "oauth_subscription":
        return PLAN
    if urlparse(account.base_url_override or "").hostname in LOCAL_HOSTS:
        return LOCAL
    return PAID


def _why(rank: tuple[int, ...]) -> str:
    account_class, unknown, price_in = rank[0], rank[1], rank[2]
    if account_class == PLAN:
        return "flat-rate plan"
    if account_class == LOCAL:
        return "local server"
    return "price unknown" if unknown else f"${price_in / 1_000_000:.2f} per 1M input tokens"


async def pick(session: AsyncSession, preferred: str = "", main_model: str | None = None) -> tuple[str, str] | None:
    """(model id, why) for side tasks, or None when no model can serve them.

    The owner's choice when it can still be routed. Otherwise the cheapest model in this order of accounts:
    flat-rate plans, servers on this PC, pay-per-token keys. Within the best account class the main model's
    family (claude with claude, glm with glm) comes first, then the lowest list price.
    """
    accounts = (await session.execute(select(Account).where(Account.state.not_in(list(SKIP_STATES))))).scalars().all()
    classes = {catalog.catalog_key(account): _account_class(account) for account in accounts}
    rows = (await session.execute(select(CatalogEntry).where(CatalogEntry.status != "retired"))).scalars().all()
    best: dict[str, tuple[int, ...]] = {}
    for row in rows:
        account_class = classes.get(row.provider)
        if account_class is None:
            continue
        rank: tuple[int, ...] = (
            account_class, int(row.price_in_micros is None), row.price_in_micros or 0, row.price_out_micros or 0
        )
        if row.model_id not in best or rank < best[row.model_id]:
            best[row.model_id] = rank
    if preferred:
        if preferred in best:
            return preferred, f"your choice, {_why(best[preferred])}"
        pinned = (await session.execute(select(PoolEntry.group_name).where(PoolEntry.group_name == preferred))).first()
        if pinned:
            return preferred, "your choice"
    if not best:
        return None
    wanted = family(main_model) if main_model else None

    def order(item: tuple[str, tuple[int, ...]]) -> tuple[int | str, ...]:
        model_id, rank = item
        return (*rank[:1], int(wanted is not None and family(model_id) != wanted), *rank[1:], model_id)

    model_id, rank = min(best.items(), key=order)
    return model_id, _why(rank)
