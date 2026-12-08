"""Backup of everything that is not a secret (FR-019): accounts, pinned pools and caps."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from aiswap import ledger
from aiswap.models import Account, AccountQuota, PoolEntry


@dataclass
class Restored:
    added: list[tuple[int, str, str]] = field(default_factory=list)  # (id, label, state)
    kept: list[str] = field(default_factory=list)  # labels that already existed and were left as they are
    skipped: list[str] = field(default_factory=list)  # subscriptions: their login cannot travel in a file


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
    text_fields = {"accounts": ("provider", "label", "kind"), "pools": ("group_name", "account_label")}
    for section, names in text_fields.items():
        if any(not isinstance(row[name], str) for row in data.get(section, []) for name in names):
            raise ValueError(f"not an aiswap export: '{section}' is malformed")
    labels = [a["label"] for a in data["accounts"]]
    positions = [(p["group_name"], p["position"]) for p in data.get("pools", [])]
    if any(not isinstance(position, int) for _group, position in positions):
        raise ValueError("not an aiswap export: 'pools' is malformed")
    if len(set(labels)) != len(labels) or len(set(positions)) != len(positions):
        raise ValueError("not an aiswap export: a label or pool position appears twice")
    for cap in data.get("caps", []):
        if (
            not isinstance(cap["account_label"], str)
            or cap["kind"] not in ledger.CAP_KINDS
            or cap["on_breach"] not in {"demote", "disable"}
            or not isinstance(cap["limit_value"], int)
            or cap["limit_value"] < 1
        ):
            raise ValueError(f"not an aiswap export: bad cap for '{cap['account_label']}'")


async def import_config(session: AsyncSession, data: Any) -> Restored:
    """Add what is missing and change nothing that exists. Imported accounts have no secret and start
    unverified (disabled ones stay disabled). The caller commits."""
    _check(data)
    result = Restored()
    ids = {a.label: a.id for a in (await session.execute(select(Account))).scalars()}
    for item in data["accounts"]:
        if item["label"] in ids:
            result.kept.append(item["label"])
            continue
        if item["kind"] != "api_key":
            result.skipped.append(item["label"])
            continue
        disabled = item.get("state") == "disabled"
        account = Account(
            provider=item["provider"],
            label=item["label"],
            kind=item["kind"],
            state="disabled" if disabled else "unverified",
            disabled_reason="disabled by owner" if disabled else None,
            secret_refs="{}",  # noqa: S106 - empty ref map, not a secret
            base_url_override=item.get("base_url_override"),
        )
        session.add(account)
        await session.flush()
        ids[account.label] = account.id
        result.added.append((account.id, account.label, account.state))

    groups = set((await session.execute(select(PoolEntry.group_name).distinct())).scalars())
    session.add_all(
        PoolEntry(
            group_name=p["group_name"],
            position=p["position"],
            account_id=ids[p["account_label"]],
            preferred=bool(p.get("preferred", False)),
        )
        for p in data.get("pools", [])
        if p["group_name"] not in groups and p["account_label"] in ids
    )

    capped = set((await session.execute(select(AccountQuota.account_id, AccountQuota.kind))).tuples())
    for cap in data.get("caps", []):
        account_id = ids.get(cap["account_label"])
        if account_id is None or (account_id, cap["kind"]) in capped:
            continue
        capped.add((account_id, cap["kind"]))
        session.add(
            AccountQuota(
                account_id=account_id, kind=cap["kind"], limit_value=cap["limit_value"], on_breach=cap["on_breach"]
            )
        )
    await session.flush()
    return result
