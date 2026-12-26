"""Async SQLite engine, pragmas and versioned migrations (research R3)."""

from __future__ import annotations

import os
from pathlib import Path

from platformdirs import user_data_dir
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

SCHEMA_VERSION = 4

# FTS5 keyword index over memory contents (standalone table; rowid = memories.id; the app
# writes and deletes alongside the memory row). Idempotent: every init runs it.
_MEMORY_FTS_DDL = "CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(content)"

# Columns added after v1. create_all() builds new tables with them; older databases get them here.
_ADDED_COLUMNS: dict[int, list[tuple[str, str, str]]] = {
    2: [
        ("catalog", "capabilities", "TEXT NOT NULL DEFAULT '[]'"),
        ("catalog", "description", "TEXT NOT NULL DEFAULT ''"),
        ("catalog", "max_output", "INTEGER"),
    ],
    4: [("memories", "embedding", "TEXT")],  # JSON float array; NULL until embeddings are enabled
}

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


def make_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)


async def init_db(engine: AsyncEngine) -> None:
    """Create schema (create_all) and apply version marker. Future migrations append here."""
    from aiswap.models import Base  # noqa: PLC0415

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        # Schema DDL carries no values: there is nothing to bind.  # nosemgrep: avoid-sqlalchemy-text
        await conn.execute(text("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)"))  # noqa: E501
        await conn.execute(text(_MEMORY_FTS_DDL))
        row = await conn.execute(text("SELECT version FROM schema_version"))
        current = row.scalar()
        if current is None:
            await conn.execute(text("INSERT INTO schema_version VALUES (:v)"), {"v": SCHEMA_VERSION})
        elif int(current) > SCHEMA_VERSION:
            msg = f"database schema v{current} is newer than app schema v{SCHEMA_VERSION}"
            raise RuntimeError(msg)
        else:
            for version in range(int(current) + 1, SCHEMA_VERSION + 1):
                for table, column, definition in _ADDED_COLUMNS.get(version, []):
                    # The table and column names below are this module's own constants, never input.
                    pragma = text(f"PRAGMA table_info({table})")  # nosemgrep: avoid-sqlalchemy-text
                    existing = {row[1] for row in (await conn.execute(pragma)).all()}
                    if column not in existing:
                        alter = f"ALTER TABLE {table} ADD COLUMN {column} {definition}"
                        ddl = text(alter)  # nosemgrep: avoid-sqlalchemy-text
                        await conn.execute(ddl)
            await conn.execute(text("UPDATE schema_version SET version = :v"), {"v": SCHEMA_VERSION})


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
