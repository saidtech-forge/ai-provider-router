"""Notification center store (FR-010/FR-018)."""

from __future__ import annotations

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from aiswap.models import Notification


async def notify(
    session: AsyncSession, kind: str, title: str, detail: str = ""
) -> Notification:
    notification = Notification(kind=kind, title=title, detail=detail)
    session.add(notification)
    await session.flush()
    return notification


async def swap_notification(
    session: AsyncSession, from_label: str, to_label: str, reason: str, pool: str
) -> Notification:
    return await notify(
        session,
        kind="swap",
        title=f"{pool}: {from_label} → {to_label}",
        detail=reason,
    )


async def cap_notification(
    session: AsyncSession, account_label: str, kind: str, action: str
) -> Notification:
    return await notify(
        session,
        kind="cap",
        title=f"{account_label}: {kind} cap reached",
        detail=f"action: {action}",
    )


async def list_notifications(session: AsyncSession, unread_only: bool = False) -> list[Notification]:
    query = select(Notification).order_by(Notification.id.desc()).limit(200)
    if unread_only:
        query = query.where(Notification.read.is_(False))
    return list((await session.execute(query)).scalars().all())


async def mark_read(session: AsyncSession, ids: list[int]) -> None:
    await session.execute(update(Notification).where(Notification.id.in_(ids)).values(read=True))
