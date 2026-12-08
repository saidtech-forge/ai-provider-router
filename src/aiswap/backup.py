"""Backup of everything that is not a secret (FR-019): accounts, pinned pools and caps."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from aiswap import ledger
from aiswap.models import Account, AccountQuota, PoolEntry


@dataclass
class Restored:
    added: list[tuple[int, str, str]] = field(default_factory=list)  # (id, label, kind)
    kept: list[str] = field(default_factory=list)  # labels that already existed and were left as they are


async def export_config(session: AsyncSession) -> dict[str, Any]:
    accounts = (await session.execute(select(Account).order_by(Account.id))).scalars().all()
    pools = (await session.execute(select(PoolEntry).order_by(PoolEntry.group_name, PoolEntry.position))).scalars()
    caps = (await session.execute(select(AccountQuota).order_by(AccountQuota.account_id))).scalars()
    labels = {a.id: a.label for a in accounts}
    return {
        "accounts": [
            {
                "provider": a.provider,
                "label": a.label,
                "kind": a.kind,
                "state": a.state,
                "secret_refs": {},
                "base_url_override": a.base_url_override,
                "tos_ack": a.tos_ack,
            }
            for a in accounts
        ],
        "pools": [
            {
                "group_name": p.group_name,
                "position": p.position,
                "account_label": labels[p.account_id],
                "preferred": p.preferred,
            }
            for p in pools
            if p.account_id in labels
        ],
        "caps": [
            {
                "account_label": labels[c.account_id],
                "kind": c.kind,
                "limit_value": c.limit_value,
                "on_breach": c.on_breach,
            }
            for c in caps
            if c.account_id in labels
        ],
        "note": "secrets excluded by design",
    }


def _check(data: Any) -> None:
    """Refuse a file that is not an aiswap export before anything is written."""
    required = {
        "accounts": {"provider", "label", "kind"},
        "pools": {"group_name", "position", "account_label"},
        "caps": {"account_label", "kind", "limit_value", "on_breach"},
    }
    if not isinstance(data, dict) or "accounts" not in data:
        raise ValueError("not an aiswap export: no 'accounts' list")
    for section, keys in required.items():
        rows = data.get(section, [])
        if not isinstance(rows, list) or any(not isinstance(row, dict) or not keys <= row.keys() for row in rows):
            raise ValueError(f"not an aiswap export: '{section}' is malformed")
    for cap in data.get("caps", []):
        if (
            cap["kind"] not in ledger.CAP_KINDS
            or cap["on_breach"] not in {"demote", "disable"}
            or not isinstance(cap["limit_value"], int)
            or cap["limit_value"] < 1
        ):
            raise ValueError(f"not an aiswap export: bad cap for '{cap['account_label']}'")


async def import_config(session: AsyncSession, data: Any) -> Restored:
    """Add what is missing. An existing account is never overwritten; imported ones start unverified and
    without a secret. A pool in the file replaces the pool of the same name. The caller commits."""
    _check(data)
    result = Restored()
    ids = {a.label: a.id for a in (await session.execute(select(Account))).scalars()}
    for item in data["accounts"]:
        if item["label"] in ids:
            result.kept.append(item["label"])
            continue
        account = Account(
            provider=item["provider"],
            label=item["label"],
            kind=item["kind"],
            state="unverified",
            secret_refs="{}",  # noqa: S106 - empty ref map, not a secret
            base_url_override=item.get("base_url_override"),
        )
        session.add(account)
        await session.flush()
        ids[account.label] = account.id
        result.added.append((account.id, account.label, account.kind))

    pools = [p for p in data.get("pools", []) if p["account_label"] in ids]
    await session.execute(delete(PoolEntry).where(PoolEntry.group_name.in_({p["group_name"] for p in pools})))
    session.add_all(
        PoolEntry(
            group_name=p["group_name"],
            position=p["position"],
            account_id=ids[p["account_label"]],
            preferred=p.get("preferred", False),
        )
        for p in pools
    )

    for cap in data.get("caps", []):
        if cap["account_label"] not in ids:
            continue
        account_id = ids[cap["account_label"]]
        await session.execute(
            delete(AccountQuota).where(AccountQuota.account_id == account_id, AccountQuota.kind == cap["kind"])
        )
        session.add(
            AccountQuota(
                account_id=account_id,
                kind=cap["kind"],
                limit_value=cap["limit_value"],
                on_breach=cap["on_breach"],
            )
        )
    await session.flush()
    return result
