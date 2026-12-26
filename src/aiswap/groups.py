"""Model groups: one logical model served by several accounts under their own provider names.

A group is an explicit account order plus the alias names it answers to (FR-3). Its order replaces
any pinned pool under those names, and routing tries the entries in that order until one serves.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from aiswap.models import Account, CatalogEntry, ModelGroup, ModelGroupAlias, ModelGroupEntry, PoolEntry


def view(
    name: str, aliases: list[str], rows: list[ModelGroupEntry], labels: dict[int, str]
) -> dict[str, Any]:
    return {
        "name": name,
        "aliases": sorted(aliases),
        "entries": [
            {
                "account_id": row.account_id,
                "account_label": labels.get(row.account_id, "?"),
                "model_id": row.model_id,
                "position": row.position,
            }
            for row in rows
        ],
    }


async def entries_of(session: AsyncSession, name: str) -> list[ModelGroupEntry]:
    rows = (
        await session.execute(
            select(ModelGroupEntry)
            .where(ModelGroupEntry.group_name == name)
            .order_by(ModelGroupEntry.position)
        )
    ).scalars().all()
    return list(rows)


async def aliases_of(session: AsyncSession) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for row in (await session.execute(select(ModelGroupAlias))).scalars().all():
        found.setdefault(row.group_name, []).append(row.alias)
    return found


async def exists(session: AsyncSession, name: str) -> bool:
    return (await session.execute(select(ModelGroup.name).where(ModelGroup.name == name))).first() is not None


async def apply(
    session: AsyncSession,
    name: str,
    aliases: list[str],
    entries: list[tuple[int, str]],
) -> tuple[bool, str]:
    """Create or replace one group. Returns (ok, error shown to the owner). The caller commits."""
    name = name.strip()
    aliases = sorted({alias.strip() for alias in aliases if alias.strip()} - {name})
    if not name or not entries:
        return False, "a group needs a name and at least one account"
    if any(not model.strip() for _account, model in entries):
        return False, "every entry needs the model name its account serves"
    account_ids = {row.id for row in (await session.execute(select(Account.id, Account.label))).all()}
    missing = [account_id for account_id, _model in entries if account_id not in account_ids]
    if missing:
        return False, f"unknown accounts: {missing}"
    taken = [
        row.alias
        for row in (await session.execute(select(ModelGroupAlias))).scalars().all()
        if row.group_name != name and row.alias in {name, *aliases}
    ]
    clash = [
        row.name
        for row in (await session.execute(select(ModelGroup))).scalars().all()
        if row.name != name and row.name in aliases
    ]
    if taken or clash:
        return False, f"already served elsewhere: {sorted({*taken, *clash})}"
    await session.execute(delete(ModelGroupAlias).where(ModelGroupAlias.group_name == name))
    await session.execute(delete(ModelGroupEntry).where(ModelGroupEntry.group_name == name))
    await session.merge(ModelGroup(name=name))
    session.add_all(
        ModelGroupEntry(group_name=name, account_id=account_id, position=position, model_id=model.strip())
        for position, (account_id, model) in enumerate(entries, start=1)
    )
    session.add_all(ModelGroupAlias(alias=alias, group_name=name) for alias in aliases)
    await session.execute(delete(PoolEntry).where(PoolEntry.group_name.in_({name, *aliases})))
    await session.flush()
    return True, ""


async def suggestions(session: AsyncSession) -> list[dict[str, Any]]:
    """Names that differ only by vendor prefix or separators, on two or more accounts (owner approves)."""
    from aiswap import router as pool_router  # noqa: PLC0415

    accounts = {a.id: a for a in (await session.execute(select(Account))).scalars().all()}
    grouped = set((await session.execute(select(ModelGroup.name))).scalars().all()) | {
        row.alias for row in (await session.execute(select(ModelGroupAlias))).scalars().all()
    }
    rows = (await session.execute(select(CatalogEntry).where(CatalogEntry.status != "retired"))).scalars().all()
    by_key: dict[str, dict[int, set[str]]] = {}
    for row in rows:
        if row.model_id in grouped:
            continue
        account = next((a for a in accounts.values() if a.label == row.provider), None)
        if account is not None:
            by_key.setdefault(pool_router.group_name_for(row.model_id), {}).setdefault(account.id, set()).add(
                row.model_id
            )
    offers = []
    for key, per_account in sorted(by_key.items()):
        models = {model for found in per_account.values() for model in found}
        if len(per_account) < 2 or len(models) < 2:
            continue
        offers.append(
            {
                "name": key,
                "aliases": sorted(models - {key}),
                "entries": [
                    {
                        "account_id": account_id,
                        "account_label": accounts[account_id].label,
                        "model_id": sorted(per_account[account_id])[0],
                    }
                    for account_id in sorted(per_account)
                ],
            }
        )
    return offers
