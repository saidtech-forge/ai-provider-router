"""Shared fixtures: real SQLite tmp DB, real OS keyring under the test service prefix,
mock provider server, gateway app client."""

from __future__ import annotations

import os

os.environ.setdefault("AISWAP_KEYRING_SERVICE", "aiswap-test")

from collections.abc import AsyncIterator  # noqa: E402

import httpx  # noqa: E402
import pytest  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402
from tests.mock_provider import MockProvider  # noqa: E402

from aiswap import db as aiswap_db  # noqa: E402
from aiswap import secrets  # noqa: E402
from aiswap.config import Settings, set_setting  # noqa: E402
from aiswap.models import Account, PoolEntry  # noqa: E402
from aiswap.proxy.app import create_app  # noqa: E402
from aiswap.proxy.context import AppState, hash_token  # noqa: E402

TOKEN = "test-proxy-token"  # noqa: S105


@pytest.fixture(autouse=True)
def _no_claude_processes_left():
    """Claude plan sessions keep CLI processes alive between requests; none may outlive a test."""
    from aiswap import plan_usage, relay  # noqa: PLC0415

    yield
    for session in list(relay.SESSIONS.values()):
        relay._close(session)
    relay.BY_CALL_ID.clear()
    relay.LEARNED.clear()
    plan_usage.USAGE.clear()


@pytest.fixture(autouse=True)
def _hour_long_cache_reset():
    """A provider's refusal of the hour-long marker is remembered for the gateway's whole life, not a test's."""
    from aiswap import engine  # noqa: PLC0415
    from aiswap.proxy import streaming  # noqa: PLC0415

    yield
    engine.LONG_CACHE_REFUSED = False
    streaming._LONG_CACHE_NOTED = False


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


@pytest.fixture()
def mock_server():
    provider = MockProvider()
    url = provider.start()
    if not url:
        provider.stop()
        msg = "mock provider failed to start"
        raise RuntimeError(msg)
    yield provider
    provider.stop()


@pytest.fixture()
def test_settings() -> Settings:
    return Settings(
        cooldown_default_s=1,
        timeout_connect_s=2,
        timeout_first_byte_s=1,
        timeout_idle_s=1,
        chain_depth=3,
        proxy_token_hash=hash_token(TOKEN),
        reuse_minutes=0,  # tests that send the same request twice mean two real calls; reuse has its own tests
    )


@pytest.fixture()
async def app_client(engine, mock_server, test_settings):
    sm = aiswap_db.make_sessionmaker(engine)
    async with sm() as session:
        await set_setting(session, "proxy_token_hash", hash_token(TOKEN))
        await session.commit()
    state = AppState(sm, test_settings, static_dir=None)
    app = create_app(state)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://127.0.0.1:8787"
    ) as client:
        client.headers["Authorization"] = f"Bearer {TOKEN}"
        yield client, sm


async def seed_account(
    session: AsyncSession,
    mock_server: MockProvider,
    label: str,
    api_key: str,
    position: int,
    group: str | None = "mock-ok",
    state: str = "active",
    provider: str = "openai",
) -> Account:
    account = Account(
        provider=provider,
        label=label,
        kind="api_key",
        state=state,
        base_url_override=mock_server.base_url,
    )
    session.add(account)
    await session.flush()
    refs = secrets.refs_for(account.id, ["api_key"])
    account.secret_refs = refs
    secrets.set_secret(account.id, "api_key", api_key)
    session.add(account)
    await session.flush()
    if group is not None:
        session.add(
            PoolEntry(group_name=group, position=position, account_id=account.id, preferred=position == 1)
        )
        await session.flush()
    return account
