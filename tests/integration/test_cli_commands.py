"""The CLI commands of contracts/cli.md against a real database, keyring and mock provider."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from sqlalchemy import select
from tests.conftest import seed_account
from typer.testing import CliRunner

from aiswap import cli, secrets
from aiswap import db as aiswap_db
from aiswap.models import Account, AccountQuota, CatalogEntry, PoolEntry


class Gateway:
    def __init__(self, path: Any) -> None:
        self.engine = aiswap_db.create_db(path)
        self.sm = aiswap_db.make_sessionmaker(self.engine)
        self.runner = CliRunner()
        self.run(aiswap_db.init_db(self.engine))

    def run(self, work: Any) -> Any:
        async def _do() -> Any:
            try:
                return await work
            finally:
                await self.engine.dispose()

        return asyncio.run(_do())

    def add(self, *rows: Any) -> None:
        async def _add() -> None:
            async with self.sm() as session:
                session.add_all(rows)
                await session.commit()

        self.run(_add())

    def seed(self, mock_server: Any, label: str, api_key: str = "key-ok", **kwargs: Any) -> int:
        async def _seed() -> int:
            async with self.sm() as session:
                account = await seed_account(session, mock_server, label, api_key, 1, **{"group": None, **kwargs})
                await session.commit()
                return account.id

        return self.run(_seed())

    def rows(self, model: Any) -> list[Any]:
        async def _rows() -> list[Any]:
            async with self.sm() as session:
                return list((await session.execute(select(model))).scalars().all())

        return self.run(_rows())

    def invoke(self, *args: str, code: int = 0) -> str:
        result = self.runner.invoke(cli.app, list(args))
        assert result.exit_code == code, (result.output, result.exception)
        return result.output


@pytest.fixture()
def gw(tmp_path, monkeypatch):
    gateway = Gateway(tmp_path / "cli.db")
    monkeypatch.setattr(cli, "_sessionmaker", lambda: gateway.sm)
    return gateway


def test_renaming_an_account_keeps_its_model_list(gw, mock_server):
    account_id = gw.seed(mock_server, "old")
    gw.seed(mock_server, "taken")
    gw.add(CatalogEntry(provider="old", model_id="mock-ok"))

    gw.invoke("accounts", "edit", str(account_id), "--label", "taken", code=2)
    gw.invoke("accounts", "edit", str(account_id), "--label", "new")

    assert sorted(a.label for a in gw.rows(Account)) == ["new", "taken"]
    assert [row.provider for row in gw.rows(CatalogEntry)] == ["new"]


def test_a_new_key_is_stored_and_checked_again(gw, mock_server):
    account_id = gw.seed(mock_server, "acc", state="unverified")

    gw.invoke("accounts", "edit", str(account_id), "--api-key", "key-ok-2")

    [account] = gw.rows(Account)
    assert account.state == "active"
    assert secrets.get_secret(json.loads(account.secret_refs)["api_key"]) == "key-ok-2"
    gw.invoke("accounts", "edit", str(account_id), code=2)  # nothing to change
    gw.invoke("accounts", "edit", "999", "--label", "x", code=1)


def test_disable_and_enable(gw, mock_server):
    account_id = gw.seed(mock_server, "acc")

    gw.invoke("accounts", "disable", str(account_id))
    assert [a.state for a in gw.rows(Account)] == ["disabled"]
    gw.invoke("accounts", "edit", str(account_id), "--api-key", "key-ok")
    assert [a.state for a in gw.rows(Account)] == ["disabled"]  # editing never re-enables
    gw.invoke("accounts", "enable", str(account_id))
    assert [a.state for a in gw.rows(Account)] == ["active"]


def test_enable_needs_the_terms_acknowledged_for_a_subscription(gw):
    gw.add(Account(provider="claude-cli", label="plan", kind="oauth_subscription", state="unsupported"))

    gw.invoke("accounts", "enable", str(gw.rows(Account)[0].id), code=2)

    assert [a.state for a in gw.rows(Account)] == ["unsupported"]


def test_export_then_import_on_a_new_machine_restores_accounts_pools_and_caps(gw, mock_server, tmp_path, monkeypatch):
    account_id = gw.seed(mock_server, "acc", group="my-model")
    gw.add(AccountQuota(account_id=account_id, kind="daily_requests", limit_value=5, on_breach="demote"))
    file = tmp_path / "backup.json"
    gw.invoke("export", str(file))
    assert "key-ok" not in file.read_text(encoding="utf-8")

    other = Gateway(tmp_path / "other.db")
    monkeypatch.setattr(cli, "_sessionmaker", lambda: other.sm)
    monkeypatch.setattr(aiswap_db, "get_engine", lambda: other.engine)
    assert "--new-key" in other.invoke("import", str(file))
    assert "left as they were: acc" in other.invoke("import", str(file))  # importing twice changes nothing

    assert [(a.label, a.state) for a in other.rows(Account)] == [("acc", "unverified")]
    assert [(p.group_name, p.position) for p in other.rows(PoolEntry)] == [("my-model", 1)]
    assert [(c.kind, c.limit_value) for c in other.rows(AccountQuota)] == [("daily_requests", 5)]


@pytest.mark.parametrize("content", ["not json", "[]", '{"accounts": [{"label": "x"}]}'])
def test_import_refuses_a_file_that_is_not_an_export(gw, tmp_path, monkeypatch, content):
    monkeypatch.setattr(aiswap_db, "get_engine", lambda: gw.engine)
    file = tmp_path / "bad.json"
    file.write_text(content, encoding="utf-8")

    gw.invoke("import", str(file), code=1)

    assert gw.rows(Account) == []
