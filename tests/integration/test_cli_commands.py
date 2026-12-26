"""The CLI commands of contracts/cli.md against a real database, keyring and mock provider."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from sqlalchemy import select
from tests.conftest import seed_account
from tests.mock_provider import MockProvider
from typer.testing import CliRunner

from aiswap import cli, secrets
from aiswap import db as aiswap_db
from aiswap.models import Account, AccountQuota, CatalogEntry, Notification, PoolEntry, UsageEvent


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


def keyless(mock_server: Any, label: str) -> Account:
    """An account whose check fails: nothing is stored to sign in with."""
    url = mock_server.base_url
    return Account(provider="openai", label=label, kind="api_key", state="active", base_url_override=url)


def test_pools_set_preferred_list_and_test(gw, mock_server):
    gw.add(keyless(mock_server, "bad"))
    gw.seed(mock_server, "good")

    gw.invoke("pools", "set", "my-model", "--order", "bad,good", "--preferred", "nobody", code=2)
    gw.invoke("pools", "set", "my-model", "--order", "bad,good", "--preferred", "good")

    assert [p.preferred for p in sorted(gw.rows(PoolEntry), key=lambda p: p.position)] == [False, True]
    assert json.loads(gw.invoke("pools", "list", "--json")) == {"my-model": ["bad", "good"]}
    output = gw.invoke("pools", "test", "my-model")
    assert "1. FAIL bad" in output and "2. ok   good" in output


def test_pools_test_exit_codes(gw, mock_server):
    gw.invoke("pools", "test", "nothing-lists-this", code=1)
    gw.add(keyless(mock_server, "bad"))
    gw.invoke("pools", "set", "my-model", "--order", "bad")
    gw.invoke("pools", "test", "my-model", code=2)


def test_notifications_are_listed_and_marked_read(gw):
    gw.add(*[Notification(kind="system", title=f"note [{n}]", detail="d") for n in range(3)])
    first = min(n.id for n in gw.rows(Notification))

    assert "note [0]" in gw.invoke("notifications", "list")
    gw.invoke("notifications", "read", code=2)
    assert "marked 1 as read" in gw.invoke("notifications", "read", str(first))
    assert len(json.loads(gw.invoke("notifications", "list", "--unread", "--json"))) == 2
    assert "marked 2 as read" in gw.invoke("notifications", "read", "--all")


def test_usage_is_filtered_by_period_group_account_and_client(gw, mock_server):
    first, second = gw.seed(mock_server, "one"), gw.seed(mock_server, "two")

    def event(request_id: str, account_id: int, pool: str, client: str, **extra: Any) -> UsageEvent:
        return UsageEvent(
            request_id=request_id,
            account_id=account_id,
            pool=pool,
            requested_model=pool,
            served_model=pool,
            status="ok",
            client_label=client,
            failover_chain="[]",
            **extra,
        )

    gw.add(
        event("a", first, "m1", "ide"),
        event("b", second, "m2", "cli"),
        event("old", first, "m1", "ide", ts="2020-01-01T00:00:00+00:00"),
    )

    def count(*args: str) -> int:
        return json.loads(gw.invoke("usage", "show", "--json", *args))["requests"]

    assert (count(), count("--day"), count("--group", "m1"), count("--client", "cli")) == (2, 2, 1, 1)
    assert (count("--account", "two"), count("--account", str(first))) == (1, 1)
    gw.invoke("usage", "show", "--account", "nobody", code=1)


def export_file(tmp_path: Any, accounts: list[dict[str, Any]], **sections: Any) -> str:
    rows = [{"provider": "openai", "kind": "api_key", **account} for account in accounts]
    file = tmp_path / "in.json"
    file.write_text(json.dumps({"accounts": rows, **sections}), encoding="utf-8")
    return str(file)


def test_import_changes_nothing_that_exists(gw, mock_server, tmp_path, monkeypatch):
    monkeypatch.setattr(aiswap_db, "get_engine", lambda: gw.engine)
    account_id = gw.seed(mock_server, "mine", group="my-model")
    gw.add(AccountQuota(account_id=account_id, kind="daily_usd", limit_value=1_000_000, on_breach="disable"))
    file = export_file(
        tmp_path,
        [{"label": "mine"}, {"label": "other"}],
        pools=[{"group_name": "my-model", "position": 1, "account_label": "other"}],
        caps=[{"account_label": "mine", "kind": "daily_usd", "limit_value": 999, "on_breach": "demote"}],
    )

    gw.invoke("import", file)

    assert [(c.limit_value, c.on_breach) for c in gw.rows(AccountQuota)] == [(1_000_000, "disable")]
    assert [p.account_id for p in gw.rows(PoolEntry)] == [account_id]


def test_import_keeps_disabled_accounts_off_and_skips_subscriptions(gw, tmp_path, monkeypatch):
    monkeypatch.setattr(aiswap_db, "get_engine", lambda: gw.engine)
    file = export_file(
        tmp_path,
        [{"label": "off", "state": "disabled"}, {"label": "plan", "kind": "oauth_subscription"}],
    )

    assert "connect again on the dashboard: plan" in gw.invoke("import", file)

    [account] = gw.rows(Account)
    gw.invoke("accounts", "edit", str(account.id), "--api-key", "key-ok")
    assert [(a.label, a.state) for a in gw.rows(Account)] == [("off", "disabled")]


@pytest.mark.parametrize(
    "accounts, pools",
    [
        ([{"label": ["x"]}], []),
        ([{"label": "a"}, {"label": "a"}], []),
        ([{"label": "a"}], [{"group_name": "g", "position": 1, "account_label": "a"}] * 2),
    ],
)
def test_import_refuses_rows_the_database_would_reject(gw, tmp_path, monkeypatch, accounts, pools):
    monkeypatch.setattr(aiswap_db, "get_engine", lambda: gw.engine)

    gw.invoke("import", export_file(tmp_path, accounts, pools=pools), code=1)

    assert gw.rows(Account) == []


def test_a_check_without_a_stored_key_does_not_make_an_account_routable(gw, mock_server):
    account = keyless(mock_server, "restored")
    account.state = "unverified"
    gw.add(account)

    assert "--new-key" in gw.invoke("accounts", "verify", str(gw.rows(Account)[0].id))

    assert [a.state for a in gw.rows(Account)] == ["unverified"]


def test_a_label_that_looks_like_markup_does_not_crash(gw, mock_server):
    account_id = gw.seed(mock_server, "acc")

    gw.invoke("accounts", "edit", str(account_id), "--label", "a[/b]")

    assert "a[/b]" in gw.invoke("accounts", "list")


def test_a_new_key_on_a_cap_disabled_account_is_checked(gw, mock_server):
    account_id = gw.seed(mock_server, "acc", state="disabled")

    gw.invoke("accounts", "edit", str(account_id), "--api-key", "key-ok")

    assert [a.state for a in gw.rows(Account)] == ["active"]



def test_groups_set_list_suggest_and_remove(gw, mock_server, monkeypatch):
    monkeypatch.setattr(aiswap_db, "get_engine", lambda: gw.engine)
    first = mock_server
    second = MockProvider(models=["mock-ok"])
    second.start()
    try:
        gw.seed(first, "buyer")
        gw.seed(second, "native")

        async def catalog() -> None:
            async with gw.sm() as session:
                session.add_all([
                    CatalogEntry(provider="buyer", model_id="acme/mock-ok"),
                    CatalogEntry(provider="native", model_id="mock_ok"),
                ])
                await session.commit()
        gw.run(catalog())

        suggested = json.loads(gw.invoke("groups", "suggest", "--json"))
        assert [s["name"] for s in suggested] == ["mock-ok"]

        order = "native:mock_ok,buyer:acme/mock-ok"
        gw.invoke("groups", "set", "mock-ok", "--order", order, "--aliases", "acme/mock-ok")
        listed = json.loads(gw.invoke("groups", "list", "--json"))
        assert listed[0]["entries"][0]["account_label"] == "native"
        assert "acme/mock-ok" in listed[0]["aliases"]

        gw.invoke("groups", "set", "other", "--order", "buyer:acme/mock-ok", "--aliases", "mock-ok", code=2)
        gw.invoke("groups", "remove", "mock-ok")
        assert gw.invoke("groups", "remove", "mock-ok", code=1)
    finally:
        second.stop()
