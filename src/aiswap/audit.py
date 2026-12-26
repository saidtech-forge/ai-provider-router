"""Config-change audit trail (FR-014)."""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from aiswap.models import AuditEntry


async def audit(
    session: AsyncSession, actor: str, action: str, entity: str, summary: Any = ""
) -> None:
    session.add(AuditEntry(actor=actor, action=action, entity=entity, summary=str(summary)))
    await session.flush()
