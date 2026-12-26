"""Background jobs: catalog refresh, health checks, ledger retention (research R6)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import Any

from sqlalchemy import delete, select

from aiswap import catalog
from aiswap import router as pool_router
from aiswap.models import Account, Cooldown, UsageEvent
from aiswap.notifier import notify

logger = logging.getLogger("aiswap.jobs")


async def _loop(name: str, interval_s: int, action: Any) -> None:
    while True:
        try:
            await action()
        except Exception as exc:  # noqa: BLE001 — jobs must never die
            logger.warning("job %s failed: %s", name, exc)
        await asyncio.sleep(interval_s)


async def refresh_catalog_job(session_factory: Any) -> None:
    async with session_factory() as session:
        await catalog.refresh_all(session)
        await session.commit()
        await sync_tool_configs(session)


async def sync_tool_configs(session: Any) -> None:
    """Tools configured earlier (OpenCode) keep a written list of models: bring it up to date."""
    from aiswap import configure, sidemodel  # noqa: PLC0415
    from aiswap.config import Settings  # noqa: PLC0415

    models = [model_id for model_id, _display in await catalog.routable_models(session)]
    small = await sidemodel.pick(session, (await Settings.load(session)).small_model)
    try:
        changed = await asyncio.to_thread(configure.sync_opencode, models, small)
    except Exception as exc:  # noqa: BLE001 — a tool's config file must never stop the gateway's jobs
        logger.warning("opencode model sync failed: %s", exc)
        return
    if changed:
        await notify(session, "system", "OpenCode model list updated", changed)
        await session.commit()


async def health_check_job(session_factory: Any) -> None:
    async with session_factory() as session:
        if await catalog.add_learned_models(session):
            await session.commit()
            await sync_tool_configs(session)
        await pool_router.expire_cooldowns(session)
        accounts = (await session.execute(select(Account))).scalars().all()
        for account in accounts:
            if account.state == "cooling":
                row = await session.get(Cooldown, account.id)
                if row is None:
                    account.state = "active"
        await pool_router.recover_capped(session)
        await session.commit()


async def retention_job(session_factory: Any, retention_days: int) -> None:
    cutoff_iso = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - retention_days * 86400))
    async with session_factory() as session:
        await session.execute(delete(UsageEvent).where(UsageEvent.ts < cutoff_iso))
        await session.commit()


def start_jobs(session_factory: Any, refresh_hours: int, retention_days: int) -> list[asyncio.Task[Any]]:
    tasks = [
        asyncio.create_task(
            _loop("catalog-refresh", refresh_hours * 3600, lambda: refresh_catalog_job(session_factory))
        ),
        asyncio.create_task(_loop("health-check", 60, lambda: health_check_job(session_factory))),
        asyncio.create_task(_loop("retention", 86400, lambda: retention_job(session_factory, retention_days))),
    ]
    return tasks


async def stop_jobs(tasks: list[asyncio.Task[Any]]) -> None:
    for task in tasks:
        task.cancel()
    for task in tasks:
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def notify_system(session_factory: Any, title: str, detail: str = "") -> None:
    async with session_factory() as session:
        await notify(session, "system", title, detail)
        await session.commit()
