"""Shared fixtures: real SQLite tmp DB, real OS keyring under the test service prefix."""

from __future__ import annotations

import os

os.environ.setdefault("AISWAP_KEYRING_SERVICE", "aiswap-test")

from collections.abc import AsyncIterator  # noqa: E402

import pytest  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402

from aiswap import db as aiswap_db  # noqa: E402


@pytest.fixture()
async def engine(tmp_path):
    eng = aiswap_db.create_db(tmp_path / "test.db")
    await aiswap_db.init_db(eng)
    yield eng
    await eng.dispose()


@pytest.fixture()
async def session(engine) -> AsyncIterator[AsyncSession]:
    sm = aiswap_db.make_sessionmaker(engine)
    async with sm() as s:
        yield s
        await s.rollback()
