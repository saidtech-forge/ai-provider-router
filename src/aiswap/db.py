"""Async SQLite engine, pragmas and versioned migrations (research R3)."""

from __future__ import annotations

import os
from pathlib import Path

from platformdirs import user_data_dir
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

SCHEMA_VERSION = 1

_engine: AsyncEngine | None = None
_sessionmaker: async_sessionmaker | None = None


def default_db_path() -> Path:
    override = os.environ.get("AISWAP_DB")
    if override:
        return Path(override)
    return Path(user_data_dir("aiswap", appauthor=False)) / "aiswap.db"


def _set_sqlite_pragmas(dbapi_connection: object, _record: object) -> None:
    cursor = dbapi_connection.cursor()  # type: ignore[attr-defined]
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.execute("PRAGMA busy_timeout=5000")
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA synchronous=NORMAL")
    cursor.close()


def create_db(path: Path | None = None) -> AsyncEngine:
    resolved = path or default_db_path()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    engine = create_async_engine(f"sqlite+aiosqlite:///{resolved}")
    event.listen(engine.sync_engine, "connect", _set_sqlite_pragmas)
    return engine


def make_sessionmaker(engine: AsyncEngine) -> async_sessionmaker:
    from sqlalchemy.ext.asyncio import AsyncSession  # noqa: PLC0415
    from sqlalchemy.orm import sessionmaker as _sm  # noqa: PLC0415

    return _sm(bind=engine, class_=AsyncSession, expire_on_commit=False)  # type: ignore[return-value]


async def init_db(engine: AsyncEngine) -> None:
    """Create schema (create_all) and apply version marker. Future migrations append here."""
    from aiswap.models import Base  # noqa: PLC0415

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.execute(text("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)"))  # noqa: E501
        row = await conn.execute(text("SELECT version FROM schema_version"))
        current = row.scalar()
        if current is None:
            await conn.execute(
                text("INSERT INTO schema_version VALUES (:v)"), {"v": SCHEMA_VERSION}
            )
        elif int(current) > SCHEMA_VERSION:
            msg = f"database schema v{current} is newer than app schema v{SCHEMA_VERSION}"
            raise RuntimeError(msg)


def get_engine() -> AsyncEngine:
    global _engine  # noqa: PLW0603
    if _engine is None:
        _engine = create_db()
    return _engine


def get_sessionmaker() -> async_sessionmaker:
    global _sessionmaker  # noqa: PLW0603
    if _sessionmaker is None:
        _sessionmaker = make_sessionmaker(get_engine())
    return _sessionmaker


async def dispose() -> None:
    global _engine, _sessionmaker  # noqa: PLW0603
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _sessionmaker = None
