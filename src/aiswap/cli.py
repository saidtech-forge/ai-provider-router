"""aiswap CLI (contracts/cli.md)."""

from __future__ import annotations

import asyncio
import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import typer
from rich.console import Console
from rich.prompt import Prompt
from sqlalchemy import delete, func, select

from aiswap import backup, secrets
from aiswap import db as aiswap_db
from aiswap import groups as groups_module
from aiswap import update as updater
from aiswap.audit import audit
from aiswap.catalog import rename_account
from aiswap.config import Settings, set_setting
from aiswap.models import (
    Account,
    AccountQuota,
    Cooldown,
    ModelGroup,
    ModelGroupAlias,
    ModelGroupEntry,
    Notification,
    PoolEntry,
    UsageEvent,
    iso_now,
)
from aiswap.notifier import list_notifications, mark_read
from aiswap.proxy.app import create_app
from aiswap.proxy.context import AppState, ensure_token


def _utf8_stdio() -> None:
    """Piped output on Windows is written in the ANSI code page, which cannot hold the arrows and the
    Arabic this CLI prints: a redirected `aiswap configure` died on its own arrow. UTF-8 holds both."""
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure") and (stream.encoding or "").lower() != "utf-8":
            stream.reconfigure(encoding="utf-8")


_utf8_stdio()

app = typer.Typer(help="aiswap — local AI provider swap gateway", no_args_is_help=True)
console = Console()
errors = Console(stderr=True)
LOCALE = {"en": "en", "ar": "ar"}


def _sessionmaker() -> Any:
    return aiswap_db.get_sessionmaker()


async def _load_settings() -> Settings:
    sm = _sessionmaker()
    async with sm() as session:
        return await Settings.load(session)


async def _ensure_token() -> None:
    token = await ensure_token(_sessionmaker())
    if token:
        console.print(
            f"[green]generated proxy token (also stored in credential manager):[/green] {token}", soft_wrap=True
        )


@app.command()
def init() -> None:
    """First-run wizard: locale, token, first account, first pool."""
    locale = Prompt.ask("Language / اللغة", choices=["en", "ar"], default="en")

    async def _init() -> None:
        await aiswap_db.init_db(aiswap_db.get_engine())
        await _ensure_token()
        sm = _sessionmaker()
        async with sm() as session:
            await set_setting(session, "locale", locale)
            label = Prompt.ask("Account label (e.g. openai-main)")
            provider = Prompt.ask("Provider (openai/anthropic/gemini/openrouter/...)", default="openai")
            api_key = Prompt.ask("API key", password=True)
            base_url = Prompt.ask("Base URL override (empty for provider default)", default="")
            from aiswap.api.management import endpoint_for  # noqa: PLC0415

            stored_provider, url = endpoint_for(provider, base_url or None)
            account = Account(provider=stored_provider, label=label, kind="api_key", state="unverified")
            if url:
                account.base_url_override = url
            session.add(account)
            await session.flush()
            account.secret_refs = secrets.refs_for(account.id, ["api_key"])
            secrets.set_secret(account.id, "api_key", api_key)
            session.add(account)
            await session.commit()
        await _report_verification(sm, account.id)

        # PC scan: import everything else found, zero effort (owner requirement)
        from aiswap.discovery import import_new  # noqa: PLC0415
        from aiswap.discovery import scan as pc_scan

        result = pc_scan()
        if result.candidates:
            for note in result.notes:
                console.print(f"[yellow]{note}[/yellow]")
            console.print(f"PC scan found {len(result.candidates)} more credential(s):")
            for candidate in result.candidates:
                console.print(f"  {candidate.provider:<12} {candidate.masked()}  [{candidate.source}]")
            if Prompt.ask("Import them as 'unverified' accounts?", choices=["y", "n"], default="y") == "y":
                sm2 = _sessionmaker()
                async with sm2() as session:
                    imported = await import_new(session, result)
                    await session.commit()
                console.print(f"[green]imported {len(imported)} account(s); verify each one before it is used[/green]")
        elif result.notes:
            for note in result.notes:
                console.print(f"[yellow]{note}[/yellow]")
        console.print("[green]Done.[/green] Point tools at http://127.0.0.1:8787/v1")
        console.print("Any model your accounts list is routed automatically (the catalogue refreshes at startup).")
        console.print("Run `aiswap configure all` to wire your tools, or `aiswap clients` for snippets.")

    asyncio.run(_init())


@app.command()
def serve(
    port: int | None = typer.Option(None, help="override port"),
    no_jobs: bool = typer.Option(False, help="disable background jobs"),
) -> None:
    """Run the gateway (foreground)."""

    async def _prepare() -> tuple:
        await aiswap_db.init_db(aiswap_db.get_engine())
        await _ensure_token()
        settings = await _load_settings()
        return _sessionmaker(), settings

    session_factory, settings = asyncio.run(_prepare())
    effective_port = port or settings.port
    if port is not None and port != settings.port:  # the relays build MCP URLs from settings.port
        async def _persist_port() -> None:
            async with _sessionmaker()() as session:
                await set_setting(session, "port", port)
                await session.commit()

        asyncio.run(_persist_port())
        settings = asyncio.run(_load_settings())
    state = AppState(session_factory, settings, static_dir=Path(__file__).parent / "static")
    application = create_app(state, scan_on_start=not no_jobs, enable_jobs=not no_jobs)

    import uvicorn  # noqa: PLC0415

    console.print(f"[green]aiswap serving on http://127.0.0.1:{effective_port}[/green]")
    uvicorn.run(application, host="127.0.0.1", port=effective_port, log_level="warning")


@app.command()
def tray() -> None:
    """Tray icon + embedded gateway (Windows)."""
    try:
        from aiswap.tray import run_tray  # noqa: PLC0415
    except ImportError:
        console.print("[red]tray requires pystray + pillow (installed on Windows builds)[/red]")
        raise typer.Exit(2) from None
    run_tray()


@app.command()
def scan(dry_run: bool = typer.Option(False, "--dry-run", help="list found credentials without importing")) -> None:
    """Scan the PC for existing AI credentials (env vars, opencode, codex, claude) and import new ones."""
    from aiswap.discovery import import_new  # noqa: PLC0415
    from aiswap.discovery import scan as pc_scan  # noqa: PLC0415

    result = pc_scan()

    async def _scan() -> None:
        if result.notes:
            for note in result.notes:
                console.print(f"[yellow]{note}[/yellow]")
        if not result.candidates:
            console.print("no importable credentials found on this PC")
            return
        console.print(f"found {len(result.candidates)} credential(s):")
        for candidate in result.candidates:
            console.print(
                f"  {candidate.label:<16} {candidate.masked()}  [{candidate.source}]"
                + (f"  base={candidate.base_url}" if candidate.base_url else "")
            )
        if dry_run:
            return
        sm = _sessionmaker()
        async with sm() as session:
            imported = await import_new(session, result)
            await session.commit()
        console.print(
            f"[green]imported {len(imported)} as 'unverified' — `aiswap accounts verify <id>` to use one[/green]"
        )

    asyncio.run(_scan())


accounts_app = typer.Typer(help="manage provider accounts", no_args_is_help=True)
app.add_typer(accounts_app, name="accounts")


@app.command("subscriptions-codex")
def subscriptions_codex(
    label: str | None = typer.Option(None, help="account label (default codex-plan)"),
) -> None:
    """Connect a ChatGPT plan served by your real `codex` CLI in its own CODEX_HOME.

    The gateway holds no OpenAI credential; the CLI signs in and renews by itself. Plan logins
    through a gateway are at your own risk — running this acknowledges that.
    """
    from aiswap import catalog, codex_cli  # noqa: PLC0415

    async def _connect() -> None:
        await aiswap_db.init_db(aiswap_db.get_engine())
        await _ensure_token()
        sm = _sessionmaker()
        async with sm() as session:
            existing = (await session.execute(select(Account).where(Account.provider == "codex"))).scalars().all()
            if existing:
                console.print(f"[yellow]a codex account already exists:[/yellow] #{existing[0].id} {existing[0].label}")
                return
            account = Account(
                provider="codex",
                label=label or "codex-plan",
                kind="oauth_subscription",
                state="unverified",
                tos_ack=True,
            )
            session.add(account)
            await session.flush()
            home = codex_cli.home_dir(account)
            await session.commit()
            console.print(f"[green]codex home created:[/green] {home}")
            logged_in, plan = await asyncio.to_thread(codex_cli.login_status, account)
            if not logged_in:
                console.print(codex_cli.login_hint(account))
                return
            account.state = "active"
            await session.commit()
            try:
                await catalog.refresh_account(session, account)
                await session.commit()
            except Exception:  # noqa: BLE001 — usable now; the daily refresh fills the list
                await session.rollback()
            console.print(f"[green]connected{f' ({plan} plan)' if plan else ''}:[/green] #{account.id} {account.label}")

    asyncio.run(_connect())


@accounts_app.command("add")
def accounts_add(
    provider: str = typer.Option(..., prompt=True),
    label: str = typer.Option(..., prompt=True),
    api_key: str = typer.Option(..., prompt=True, hide_input=True),
    base_url: str = typer.Option("", help="base URL override for OpenAI-compatible endpoints"),
) -> None:
    async def _add() -> int:
        sm = _sessionmaker()
        async with sm() as session:
            exists = (await session.execute(select(Account).where(Account.label == label))).scalars().first()
            if exists is not None:
                console.print(f"label '{label}' already exists", markup=False)
                return 1
            from aiswap.api.management import endpoint_for  # noqa: PLC0415

            stored_provider, url = endpoint_for(provider, base_url or None)
            account = Account(provider=stored_provider, label=label, kind="api_key", state="unverified")
            if url:
                account.base_url_override = url
            session.add(account)
            await session.flush()
            account.secret_refs = secrets.refs_for(account.id, ["api_key"])
            secrets.set_secret(account.id, "api_key", api_key)
            session.add(account)
            await session.commit()
            console.print(f"added account #{account.id} '{label}'", markup=False)
            await _report_verification(sm, account.id)
            return 0

    raise typer.Exit(asyncio.run(_add()))


async def _report_verification(session_factory: Any, account_id: int) -> None:
    """A new account is routed only once it is verified: check it now and say what happened."""
    from aiswap.api.management import NO_CREDENTIAL, PENDING_CHECK, verify_account_now  # noqa: PLC0415

    outcome = await verify_account_now(session_factory, account_id)
    if outcome is None:
        return
    ok, detail = outcome
    again = f"`aiswap accounts verify {account_id}`"
    if ok:
        console.print(f"[green]verified ({detail}): the account takes part in routing[/green]")
    elif detail == NO_CREDENTIAL:
        console.print(f"[yellow]{detail}: run `aiswap accounts edit {account_id} --new-key`[/yellow]")
    elif detail == PENDING_CHECK:
        fix = f"`aiswap accounts edit {account_id} --base-url URL`"
        console.print(f"[yellow]{detail}: it stays unused. Run {fix}[/yellow]")
    else:
        console.print(f"[yellow]check failed ({detail}): marked unhealthy. Fix it, then run {again}[/yellow]")


@accounts_app.command("verify")
def accounts_verify(account_id: int = typer.Argument(...)) -> None:
    """Check an account against its provider; an account is routed only once it is verified."""

    async def _verify() -> int:
        sm = _sessionmaker()
        async with sm() as session:
            if await session.get(Account, account_id) is None:
                console.print(f"[red]no account #{account_id}[/red]")
                return 1
        await _report_verification(sm, account_id)
        return 0

    raise typer.Exit(asyncio.run(_verify()))


@accounts_app.command("list")
def accounts_list(as_json: bool = typer.Option(False, "--json")) -> None:
    async def _list() -> list[dict]:
        sm = _sessionmaker()
        async with sm() as session:
            accounts = (await session.execute(select(Account).order_by(Account.id))).scalars().all()
            return [
                {"id": a.id, "provider": a.provider, "label": a.label, "kind": a.kind, "state": a.state}
                for a in accounts
            ]

    rows = asyncio.run(_list())
    if as_json:
        console.print_json(json.dumps(rows))
    else:
        for row in rows:
            line = f"#{row['id']} {row['label']} [{row['provider']}] {row['kind']} → {row['state']}"
            console.print(line, markup=False)


@accounts_app.command("remove")
def accounts_remove(account_id: int, confirm: bool = typer.Option(True)) -> None:
    async def _remove() -> None:
        sm = _sessionmaker()
        async with sm() as session:
            account = await session.get(Account, account_id)
            if account is None:
                console.print("[red]not found[/red]")
                return
            secrets.delete_account_secrets(account.secret_refs)
            entries = (
                (await session.execute(select(PoolEntry).where(PoolEntry.account_id == account_id))).scalars().all()
            )
            for entry in entries:
                await session.delete(entry)
            await session.delete(account)
            await session.commit()
            console.print(f"[green]removed '{account.label}' and its pool entries[/green]")

    asyncio.run(_remove())


async def _set_enabled(account_id: int, enabled: bool) -> int:
    sm = _sessionmaker()
    async with sm() as session:
        account = await session.get(Account, account_id)
        if account is None:
            errors.print(f"[red]no account #{account_id}[/red]")
            return 1
        if enabled and account.kind == "oauth_subscription" and not account.tos_ack:
            errors.print("[red]acknowledge the provider's terms on the dashboard first[/red]")
            return 2
        recheck = enabled and account.state in {"disabled", "unsupported", "unverified"}
        if not enabled:
            account.state, account.disabled_reason = "disabled", "disabled by owner"
        else:
            account.state, account.disabled_reason = "unverified" if recheck else "active", None
        await audit(session, "cli", "accounts.edit", f"account:{account_id}", f"enabled={enabled}")
        await session.commit()
        console.print(f"{account.label} → {account.state}", markup=False)
    if recheck:
        await _report_verification(sm, account_id)
    return 0


@accounts_app.command("enable")
def accounts_enable(account_id: int, disable: bool = typer.Option(False, "--disable")) -> None:
    """Put an account back into service (it is checked again first)."""
    raise typer.Exit(asyncio.run(_set_enabled(account_id, not disable)))


@accounts_app.command("disable")
def accounts_disable(account_id: int) -> None:
    """Take an account out of routing until you enable it."""
    raise typer.Exit(asyncio.run(_set_enabled(account_id, False)))


@accounts_app.command("edit")
def accounts_edit(
    account_id: int,
    label: str = typer.Option("", help="new label"),
    base_url: str = typer.Option("", help="new base URL"),
    api_key: str = typer.Option("", help="new API key (or --new-key to type it hidden)"),
    new_key: bool = typer.Option(False, "--new-key", help="prompt for a new API key"),
) -> None:
    """Change an account's label, base URL or API key; a new URL or key is checked again."""
    if new_key:
        api_key = typer.prompt("API key", hide_input=True)
    if not (label or base_url or api_key):
        raise typer.BadParameter("give --label, --base-url, --api-key or --new-key")

    async def _edit() -> int:
        from aiswap.api.management import endpoint_for  # noqa: PLC0415

        sm = _sessionmaker()
        async with sm() as session:
            account = await session.get(Account, account_id)
            if account is None:
                errors.print(f"[red]no account #{account_id}[/red]")
                return 1
            if (base_url or api_key) and account.kind != "api_key":
                errors.print("[red]a subscription login has no key or URL to change; connect it again[/red]")
                return 2
            if label and not await rename_account(session, account, label):
                errors.print(f"label '{label}' already exists", markup=False)
                return 2
            if base_url:
                account.provider, account.base_url_override = endpoint_for(account.provider, base_url)
            if api_key:
                account.secret_refs = secrets.refs_for(account.id, ["api_key"])
                secrets.set_secret(account.id, "api_key", api_key)
            # an account a cap disabled comes back on its own, so it needs the check now
            held = account.state == "unsupported" or account.disabled_reason == "disabled by owner"
            recheck = bool(base_url or api_key) and not held
            if recheck:
                account.state = "unverified"
                await session.execute(delete(Cooldown).where(Cooldown.account_id == account_id))
            changed = [n for n, v in (("label", label), ("base_url", base_url), ("api_key", api_key)) if v]
            await audit(session, "cli", "accounts.edit", f"account:{account_id}", ",".join(changed))
            await session.commit()
            console.print(f"updated {account.label}: {', '.join(changed)}", markup=False)
        if recheck:
            await _report_verification(sm, account_id)
        return 0

    raise typer.Exit(asyncio.run(_edit()))


pools_app = typer.Typer(
    help="pin an explicit account order for one model (optional: routing is automatic)",
    no_args_is_help=True,
)
app.add_typer(pools_app, name="pools")


@pools_app.command("set")
def pools_set(
    group: str,
    order: str = typer.Option(..., help="comma-separated account labels in priority order"),
    preferred: str = typer.Option("", help="label named in swap notices; the first of --order by default"),
) -> None:
    """Pin an explicit account order for one model; without a pin it is routed automatically."""
    labels = [x.strip() for x in order.split(",") if x.strip()]
    if preferred and preferred not in labels:
        raise typer.BadParameter("must be one of the accounts in --order", param_hint="--preferred")

    async def _set() -> None:
        sm = _sessionmaker()
        async with sm() as session:
            accounts = (await session.execute(select(Account))).scalars().all()
            by_label = {a.label: a for a in accounts}
            missing = [x for x in labels if x not in by_label]
            if missing:
                console.print(f"[red]unknown accounts: {missing}[/red]")
                raise SystemExit(1)
            old = (await session.execute(select(PoolEntry).where(PoolEntry.group_name == group))).scalars().all()
            for entry in old:
                await session.delete(entry)
            for position, label in enumerate(labels, start=1):
                session.add(
                    PoolEntry(
                        group_name=group,
                        position=position,
                        account_id=by_label[label].id,
                        preferred=label == (preferred or labels[0]),
                    )
                )
            await session.commit()
            console.print(f"[green]pool '{group}' = {' → '.join(labels)}[/green]")

    asyncio.run(_set())


@pools_app.command("list")
def pools_list(as_json: bool = typer.Option(False, "--json")) -> None:
    async def _list() -> dict[str, list[str]]:
        async with _sessionmaker()() as session:
            data = await backup.export_config(session)
        groups: dict[str, list[str]] = {}
        for entry in data["pools"]:
            groups.setdefault(entry["group_name"], []).append(entry["account_label"])
        return groups

    groups = asyncio.run(_list())
    if as_json:
        console.print_json(json.dumps(groups))
        return
    for group, labels in groups.items():
        console.print(f"{group}: {' → '.join(labels)}", markup=False)


@pools_app.command("test")
def pools_test(group: str) -> None:
    """Check each account that would serve this model, in order. Exit 2 when none passes."""
    from aiswap.api.management import check_pool  # noqa: PLC0415

    results = asyncio.run(check_pool(_sessionmaker(), group))
    if results is None:
        errors.print(f"no verified, enabled account lists '{group}'", markup=False)
        raise typer.Exit(1)
    for position, row in enumerate(results, start=1):
        mark = "ok  " if row["ok"] else "FAIL"
        console.print(f"{position}. {mark} {row['label']}: {row['detail']}", markup=False)
    raise typer.Exit(0 if any(row["ok"] for row in results) else 2)


@pools_app.command("remove")
def pools_remove(group: str) -> None:
    async def _remove() -> None:
        sm = _sessionmaker()
        async with sm() as session:
            old = (await session.execute(select(PoolEntry).where(PoolEntry.group_name == group))).scalars().all()
            for entry in old:
                await session.delete(entry)
            await session.commit()
        console.print(f"[green]removed pool '{group}'[/green]")

    asyncio.run(_remove())


usage_app = typer.Typer(help="usage and spend", no_args_is_help=True)
app.add_typer(usage_app, name="usage")


@usage_app.command("show")
def usage_show(
    month: bool = typer.Option(True, "--month/--day", help="this month, or today (UTC)"),
    group: str = typer.Option("", help="only this model or pool"),
    account: str = typer.Option("", help="only this account (label or id)"),
    client: str = typer.Option("", help="only this client"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    period = iso_now()[: 7 if month else 10]

    async def _show() -> dict[str, Any] | None:
        async with _sessionmaker()() as session:
            query = select(
                func.count(),
                func.coalesce(func.sum(UsageEvent.tokens_in), 0),
                func.coalesce(func.sum(UsageEvent.tokens_out), 0),
                func.coalesce(func.sum(UsageEvent.cost_micros), 0),
            ).where(UsageEvent.ts.startswith(period))
            if group:
                query = query.where(UsageEvent.pool == group)
            if client:
                query = query.where(UsageEvent.client_label == client)
            if account:
                match = Account.id == int(account) if account.isdigit() else Account.label == account
                found = (await session.execute(select(Account.id).where(match))).scalar_one_or_none()
                if found is None:
                    return None
                query = query.where(UsageEvent.account_id == found)
            requests, tokens_in, tokens_out, cost = (await session.execute(query)).one()
            notices = (
                await session.execute(
                    select(Notification).where(Notification.kind == "swap").order_by(Notification.id.desc()).limit(5)
                )
            ).scalars()
            return {
                "period": period,
                "requests": requests,
                "tokens_in": tokens_in,
                "tokens_out": tokens_out,
                "cost_micros": cost,
                "cost_usd": cost / 1_000_000,
                "recent_swaps": [{"ts": n.ts, "title": n.title, "detail": n.detail} for n in notices],
            }

    data = asyncio.run(_show())
    if data is None:
        errors.print(f"no account '{account}'", markup=False)
        raise typer.Exit(1)
    if as_json:
        console.print_json(json.dumps(data))
        return
    cost = (
        f"est. cost: ${data['cost_usd']:.4f}"
        if data["cost_micros"] or not data["requests"]
        else "est. cost: $0 (no price known for these models; see the Models page)"
    )
    console.print(
        f"{period}  requests: {data['requests']}  tokens: {data['tokens_in']}/{data['tokens_out']}  {cost}",
        markup=False,
    )
    for swap in data["recent_swaps"]:
        console.print(f"  swap {swap['ts'][:16]} {swap['title']} ({swap['detail']})", markup=False)


notifications_app = typer.Typer(help="the notification center in the terminal", no_args_is_help=True)
app.add_typer(notifications_app, name="notifications")


@notifications_app.command("list")
def notifications_list(
    unread: bool = typer.Option(False, "--unread"), as_json: bool = typer.Option(False, "--json")
) -> None:
    async def _list() -> list[dict[str, Any]]:
        async with _sessionmaker()() as session:
            return [
                {"id": n.id, "ts": n.ts, "kind": n.kind, "title": n.title, "detail": n.detail, "read": n.read}
                for n in await list_notifications(session, unread)
            ]

    rows = asyncio.run(_list())
    if as_json:
        console.print_json(json.dumps(rows))
        return
    for row in rows:
        new = " " if row["read"] else "*"
        console.print(f"{new} #{row['id']} {row['ts'][:16]} {row['title']}: {row['detail']}", markup=False)


@notifications_app.command("read")
def notifications_read(
    ids: list[int] = typer.Argument(None), everything: bool = typer.Option(False, "--all")  # noqa: B008
) -> None:
    """Mark notifications as read: by id, or --all."""
    if not ids and not everything:
        raise typer.BadParameter("give notification ids or --all")

    async def _read() -> int:
        async with _sessionmaker()() as session:
            unread = set((await session.execute(select(Notification.id).where(Notification.read.is_(False)))).scalars())
            chosen = list(unread if everything else unread & set(ids))
            await mark_read(session, chosen)
            await session.commit()
            return len(chosen)

    console.print(f"marked {asyncio.run(_read())} as read")


groups_app = typer.Typer(
    help="one model served by several accounts, in your explicit order", no_args_is_help=True
)
app.add_typer(groups_app, name="groups")


memory_app = typer.Typer(help="local memory across conversations (enable with memory_enabled)", no_args_is_help=True)
app.add_typer(memory_app, name="memory")


def _memory_context(scope: str | None = None) -> tuple[str, str]:
    """(scope, subject): explicit global is unscoped; explicit project/agent keys on this folder;
    default is project memory for the current folder."""
    if scope == "global":
        return "global", ""
    if scope in ("project", "agent"):
        return scope, str(Path.cwd())[:200]
    return "project", str(Path.cwd())[:200]


@memory_app.command("save")
def memory_save(
    content: str,
    scope: str | None = typer.Option(None, help="project | agent | global (default: project, this folder)"),
) -> None:
    """Store one durable fact for recall in later conversations."""
    from aiswap import memory as memory_mod  # noqa: PLC0415

    scope, subject = _memory_context(scope)

    async def _save() -> int | None:
        async with _sessionmaker()() as session:
            memory_id = await memory_mod.save(session, content, scope, subject, "manual")
            await session.commit()
            return memory_id

    memory_id = asyncio.run(_save())
    if memory_id is None:
        console.print("[yellow]nothing saved (empty content)[/yellow]")
    else:
        console.print(f"[green]saved memory #{memory_id}[/green] scope={scope} subject={subject}")


@memory_app.command("search")
def memory_search(query: str, scope: str | None = typer.Option(None, help="restrict to one scope")) -> None:
    """Recall: keyword match with entity boost, best first."""
    from aiswap import memory as memory_mod  # noqa: PLC0415

    scope, subject = _memory_context(scope)

    async def _search() -> list[dict[str, Any]]:
        async with _sessionmaker()() as session:
            return await memory_mod.search(session, query, scope, subject)

    found = asyncio.run(_search())
    if not found:
        console.print("no memories matched")
        return
    for item in found:
        console.print(f"#{item['id']} [{item['scope']}] {item['content']}")


@memory_app.command("forget")
def memory_forget(query: str, scope: str | None = typer.Option(None, help="restrict to one scope")) -> None:
    """Remove matching memories (case-insensitive substring)."""
    from aiswap import memory as memory_mod  # noqa: PLC0415

    scope, subject = _memory_context(scope)

    async def _forget() -> int:
        async with _sessionmaker()() as session:
            removed = await memory_mod.forget(session, query, scope, subject)
            await session.commit()
            return removed

    console.print(f"removed {asyncio.run(_forget())} memory(ies)")


def _parse_order(order: str) -> list[tuple[str, str]]:
    """`label:model,label:model`; a bare label keeps the model it already lists under that name."""
    pairs = []
    for piece in (part.strip() for part in order.split(",")):
        if not piece:
            continue
        label, _, model = piece.partition(":")
        if not label.strip():
            raise typer.BadParameter(f"missing an account label in '{piece}'", param_hint="--order")
        if not model.strip():
            raise typer.BadParameter(f"give label:model for '{label}'", param_hint="--order")
        pairs.append((label.strip(), model.strip()))
    if not pairs:
        raise typer.BadParameter("give at least one label:model", param_hint="--order")
    return pairs


@groups_app.command("set")
def groups_set(
    name: str,
    order: str = typer.Option(..., help="label:model,label:model in the order to try them"),
    aliases: str = typer.Option("", help="comma-separated other names that reach this group"),
) -> None:
    """Create or replace a model group; its order replaces any pin under the same names."""
    pairs = _parse_order(order)
    model_names = [model for _label, model in pairs if model]
    given = [alias.strip() for alias in aliases.split(",") if alias.strip()]

    async def _set() -> int:
        from aiswap.audit import audit  # noqa: PLC0415

        async with _sessionmaker()() as session:
            labels = {a.label: a for a in (await session.execute(select(Account))).scalars().all()}
            unknown = [label for label, _model in pairs if label not in labels]
            if unknown:
                errors.print(f"unknown accounts: {unknown}", markup=False)
                return 1
            entries = [(labels[label].id, model or name) for label, model in pairs]
            ok, error = await groups_module.apply(session, name, given or model_names, entries)
            if not ok:
                errors.print(error, markup=False)
                return 2
            await audit(session, "cli", "groups.set", f"group:{name}", f"{len(entries)} entries")
            await session.commit()
        console.print(f"group '{name}' = {' -> '.join(label for label, _model in pairs)}", markup=False)
        return 0

    raise typer.Exit(asyncio.run(_set()))


@groups_app.command("list")
def groups_list(as_json: bool = typer.Option(False, "--json")) -> None:
    async def _list() -> list[dict[str, Any]]:
        async with _sessionmaker()() as session:
            labels = {a.id: a.label for a in (await session.execute(select(Account))).scalars().all()}
            aliases = await groups_module.aliases_of(session)
            return [
                groups_module.view(
                    group.name, aliases.get(group.name, []), await groups_module.entries_of(session, group.name), labels
                )
                for group in (await session.execute(select(ModelGroup).order_by(ModelGroup.name))).scalars().all()
            ]

    rows = asyncio.run(_list())
    if as_json:
        console.print_json(json.dumps(rows))
        return
    for row in rows:
        order = " -> ".join(f"{entry['account_label']}:{entry['model_id']}" for entry in row["entries"])
        alias = f"  (also: {', '.join(row['aliases'])})" if row["aliases"] else ""
        console.print(f"{row['name']} = {order}{alias}", markup=False)


@groups_app.command("remove")
def groups_remove(name: str) -> None:
    async def _remove() -> int:
        from aiswap.audit import audit  # noqa: PLC0415

        async with _sessionmaker()() as session:
            if not await groups_module.exists(session, name):
                errors.print(f"no group '{name}'", markup=False)
                return 1
            await session.execute(delete(ModelGroupAlias).where(ModelGroupAlias.group_name == name))
            await session.execute(delete(ModelGroupEntry).where(ModelGroupEntry.group_name == name))
            await session.execute(delete(ModelGroup).where(ModelGroup.name == name))
            await audit(session, "cli", "groups.remove", f"group:{name}")
            await session.commit()
        console.print(f"removed group '{name}'", markup=False)
        return 0

    raise typer.Exit(asyncio.run(_remove()))


@groups_app.command("suggest")
def groups_suggest(as_json: bool = typer.Option(False, "--json")) -> None:
    """Names the same model is listed under by two or more accounts; approve with `groups set`."""

    async def _suggest() -> list[dict[str, Any]]:
        async with _sessionmaker()() as session:
            return await groups_module.suggestions(session)

    offers = asyncio.run(_suggest())
    if as_json:
        console.print_json(json.dumps(offers))
        return
    if not offers:
        console.print("nothing to suggest")
    for offer in offers:
        order = ",".join(f"{entry['account_label']}:{entry['model_id']}" for entry in offer["entries"])
        flag_aliases = ",".join(offer["aliases"])
        console.print(
            f"{offer['name']}: aiswap groups set {offer['name']} --order {order} --aliases {flag_aliases}",
            markup=False,
        )


caps_app = typer.Typer(help="spend and request caps per account", no_args_is_help=True)
app.add_typer(caps_app, name="caps")

CAP_KINDS = ("rpm", "daily_requests", "monthly_requests", "daily_usd", "monthly_usd")


def _cap_value(kind: str, limit: float) -> int:
    """Caps are stored as whole numbers: requests as they are, dollars as micro-USD."""
    dollars = kind.endswith("_usd")
    whole = int(Decimal(str(limit)) * (1_000_000 if dollars else 1))
    if whole < 1:
        least = "one dollar" if dollars else "1"
        raise typer.BadParameter(f"must be at least {least} for {kind}", param_hint="--limit")
    return whole


def _shown_limit(kind: str, value: int) -> str:
    return f"${value / 1_000_000:g}" if kind.endswith("_usd") else f"{value} requests"


def _window(kind: str) -> str:
    return {"rpm": "minute", "daily": "day", "monthly": "month"}[kind.split("_")[0]]


async def caps_overview(session_factory: Any) -> list[tuple[str, str, str, str]]:
    """(account label, kind, shown limit, on breach) for every cap."""
    async with session_factory() as session:
        quotas = (await session.execute(select(AccountQuota).order_by(AccountQuota.account_id))).scalars().all()
        rows = []
        for quota in quotas:
            account = await session.get(Account, quota.account_id)
            label = account.label if account else f"account {quota.account_id}"
            rows.append((label, quota.kind, _shown_limit(quota.kind, quota.limit_value), quota.on_breach))
        return rows


async def caps_apply(session_factory: Any, account_id: int, kind: str, value: int, on_breach: str) -> str | None:
    """Set or change one cap; the account's label, or None when there is no such account."""
    from aiswap import router as pool_router  # noqa: PLC0415

    async with session_factory() as session:
        account = await session.get(Account, account_id)
        if account is None:
            return None
        existing = (
            (
                await session.execute(
                    select(AccountQuota).where(AccountQuota.account_id == account_id, AccountQuota.kind == kind)
                )
            )
            .scalars()
            .first()
        )
        if existing is not None:
            existing.limit_value, existing.on_breach = value, on_breach
        else:
            session.add(AccountQuota(account_id=account_id, kind=kind, limit_value=value, on_breach=on_breach))
        await session.flush()
        await pool_router.recover_capped(session)  # a wider cap may let the account back in at once
        await session.commit()
        return account.label


async def caps_take_off(session_factory: Any, account_id: int, kind: str) -> str | None:
    """Remove one cap; the account's label, or None when the account has no such cap."""
    from aiswap import router as pool_router  # noqa: PLC0415

    async with session_factory() as session:
        account = await session.get(Account, account_id)
        row = (
            (
                await session.execute(
                    select(AccountQuota).where(AccountQuota.account_id == account_id, AccountQuota.kind == kind)
                )
            )
            .scalars()
            .first()
        )
        if row is None:
            return None
        await session.delete(row)
        await session.flush()
        await pool_router.recover_capped(session)  # back in service when this cap was holding it back
        await session.commit()
        return account.label if account else f"account {account_id}"


@caps_app.command("list")
def caps_list(as_json: bool = typer.Option(False, "--json")) -> None:
    """Show every cap with the account it protects."""
    rows = asyncio.run(caps_overview(_sessionmaker()))
    if as_json:
        keys = ("account", "kind", "limit", "on_breach")
        console.print_json(json.dumps([dict(zip(keys, row, strict=True)) for row in rows]))
        return
    if not rows:
        console.print("no caps set")
    for label, kind, limit, on_breach in rows:
        console.print(f"{label:<32} {kind:<16} {limit:<14} then {on_breach}")


@caps_app.command("set")
def caps_set(
    account_id: int,
    kind: str = typer.Option(..., help="rpm, daily_requests, monthly_requests, daily_usd or monthly_usd"),
    limit: float = typer.Option(..., help="requests, or dollars for the usd kinds (e.g. 2)"),
    on_breach: str = typer.Option(
        "demote", help="demote: rests until its window resets; disable: stays off until you enable it"
    ),
) -> None:
    """Cap what one account may use, e.g. `aiswap caps set 4 --kind daily_usd --limit 2`."""
    if kind not in CAP_KINDS:
        raise typer.BadParameter(f"must be one of: {', '.join(CAP_KINDS)}", param_hint="--kind")
    if on_breach not in {"demote", "disable"}:
        raise typer.BadParameter("must be demote or disable", param_hint="--on-breach")
    value = _cap_value(kind, limit)

    label = asyncio.run(caps_apply(_sessionmaker(), account_id, kind, value, on_breach))

    if label is None:
        console.print(f"[red]no account has id {account_id} (see `aiswap accounts list`)[/red]")
        raise typer.Exit(1)
    console.print(
        f"[green]{label}: at most {_shown_limit(kind, value)} per {_window(kind)}, then {on_breach}[/green]"
    )


@caps_app.command("remove")
def caps_remove(account_id: int, kind: str) -> None:
    """Take one cap off an account; it returns to service at once if that cap was holding it back."""
    label = asyncio.run(caps_take_off(_sessionmaker(), account_id, kind))

    if label is None:
        console.print(f"[yellow]account {account_id} has no {kind} cap[/yellow]")
    else:
        console.print(f"[green]{label}: {kind} cap removed[/green]")


@app.command()
def doctor() -> None:
    """One-screen diagnostics."""

    async def _doctor() -> int:
        import httpx  # noqa: PLC0415

        failures = 0
        sm = _sessionmaker()
        async with sm() as session:
            try:
                (await session.execute(select(func_count()))).scalar_one()
                console.print("[green]database: ok[/green]")
            except Exception as exc:  # noqa: BLE001
                failures += 1
                console.print(f"[red]database: {exc}[/red]")
            try:
                secrets.get_secret("account:0:api_key")
                console.print("[green]keyring: ok[/green]")
            except Exception as exc:  # noqa: BLE001
                failures += 1
                console.print(f"[red]keyring: {exc}[/red]")
            accounts = (await session.execute(select(Account))).scalars().all()
            for account in accounts:
                if not account.base_url_override:
                    console.print(f"[yellow]account {account.label}: provider-native check pending[/yellow]")
                    continue
                from json import loads  # noqa: PLC0415

                key_ref = loads(account.secret_refs).get("api_key")
                key = secrets.get_secret(key_ref) if key_ref else None
                try:
                    async with httpx.AsyncClient(timeout=8) as client:
                        response = await client.get(
                            f"{account.base_url_override.rstrip('/')}/models",
                            headers={"Authorization": f"Bearer {key}"} if key else {},
                        )
                    ok = response.status_code < 500
                    failures += 0 if ok else 1
                    color = "green" if ok else "red"
                    console.print(f"[{color}]account {account.label}: HTTP {response.status_code}[/{color}]")
                except Exception as exc:  # noqa: BLE001
                    failures += 1
                    console.print(f"[red]account {account.label}: {exc}[/red]")
        return failures

    def func_count() -> Any:
        from sqlalchemy import func  # noqa: PLC0415

        from aiswap.models import Account  # noqa: PLC0415

        return select(func.count()).select_from(Account)

    failures = asyncio.run(_doctor())
    raise typer.Exit(2 if failures else 0)


@app.command()
def clients() -> None:
    """Print ready-to-paste configs for client tools + honest limitations."""

    try:
        settings = asyncio.run(_load_settings())
        del settings
        base = "http://127.0.0.1:8787"
        console.print("[bold]Point these tools at the gateway[/bold]")
        opencode_cfg = (
            '{"provider": {"aiswap": {"npm": "@ai-sdk/openai-compatible", "options": '
            f'{{"baseURL": "{base}/v1", "apiKey": "<proxy token>"}}}}}}'
        )
        snippets = [
            ("opencode", opencode_cfg),
            ("claude-code", f"set ANTHROPIC_BASE_URL={base}\nset ANTHROPIC_AUTH_TOKEN=<proxy token>"),
            (
                "vscode-extensions (Cline/Roo/Continue)",
                f"Base URL: {base}/v1 - API Key: <proxy token> - Provider: OpenAI Compatible",
            ),
            ("generic-openai", f"OPENAI_BASE_URL={base}/v1  OPENAI_API_KEY=<proxy token>"),
        ]
        for tool, snippet in snippets:
            console.print(f"\n[bold cyan]{tool}[/bold cyan]\n{snippet}")
        console.print("\n[bold]Limitations[/bold]")
        for line in [
            "ChatGPT desktop chat: not supported (endpoint hard-wired)",
            "Claude Desktop chat: partial (chat model not swappable; MCP later)",
            "Multica: native via its agents (they point at the gateway)",
        ]:
            console.print(f"  - {line}")
        console.print("\n[bold]Automatic setup[/bold]")
        console.print(
            "  aiswap configure all        # writes opencode + Continue configs (with backups); --rollback undoes"
        )
        console.print("  aiswap configure vscode     # 30-second manual steps for Cline/Roo/Kilo")
        console.print("  aiswap scan                 # find + import credentials already on this PC")
    except Exception as exc:  # noqa: BLE001
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(2) from exc


@app.command()
def refresh() -> None:
    """Refresh the model catalog now."""
    from aiswap.catalog import refresh_all  # noqa: PLC0415

    async def _refresh() -> None:
        sm = _sessionmaker()
        async with sm() as session:
            results = await refresh_all(session)
            await session.commit()
            for result in results:
                color = "green" if result["result"] == "ok" else "red"
                console.print(f"[{color}]{result['provider']}: {result['result']} {result.get('detail', '')}[/{color}]")

    asyncio.run(_refresh())


service_app = typer.Typer(help="autostart management", no_args_is_help=True)
app.add_typer(service_app, name="service")


@service_app.command("install")
def service_install() -> None:
    from aiswap.service.servicectl import install  # noqa: PLC0415

    console.print(install())


@service_app.command("uninstall")
def service_uninstall(purge_keys: bool = typer.Option(False, "--purge-keys")) -> None:
    from aiswap.service.servicectl import uninstall  # noqa: PLC0415

    console.print(uninstall(purge_keys))


@app.command(context_settings={"allow_extra_args": True, "ignore_unknown_options": True}, add_help_option=False)
def update(ctx: typer.Context) -> None:
    """Upgrade the provider engine (LiteLLM) and report new providers; --check only reports."""
    raise typer.Exit(updater.main(ctx.args))


@app.command()
def update_check() -> None:
    """Report whether a newer provider engine exists (same as `update --check`)."""
    raise typer.Exit(updater.main(["--check"]))


configure_app = typer.Typer(help="auto-configure client tools to use the gateway", no_args_is_help=True)
app.add_typer(configure_app, name="configure")


def _pools_for_config() -> list[str]:
    """Model ids a tool can pick: everything the catalogue lists plus pinned pool names."""
    from aiswap.catalog import routable_models  # noqa: PLC0415

    async def _models() -> list[str]:
        sm = _sessionmaker()
        async with sm() as session:
            return [model_id for model_id, _display in await routable_models(session)]

    return asyncio.run(_models())


ROLLBACK_HELP = "remove only the aiswap entries again (a backup is taken first)"
SMALL_HELP = (
    "model for side tasks such as titles and summaries: a model id, 'auto' (the cheapest flat-rate model) or 'none'"
)


def _side_model(option: str, main_model: str | None) -> Any:
    """(model, why) for a tool's side tasks: the owner's choice, or the automatic pick."""
    from aiswap import sidemodel  # noqa: PLC0415

    if option == "none":
        return None
    if option != "auto":
        return option, "your choice"

    async def _pick() -> tuple[str, str] | None:
        sm = _sessionmaker()
        async with sm() as session:
            return await sidemodel.pick(session, (await Settings.load(session)).small_model, main_model)

    return asyncio.run(_pick())


@configure_app.command("claude-code")
def configure_claude_code(
    project: Path = typer.Option(None, "--project", help="configure only this project folder (recommended)"),  # noqa: B008
    model: str = typer.Option(None, "--model", help="model id for every Claude Code slot, e.g. glm-5.3"),
    small_model: str = typer.Option("auto", "--small-model", help=SMALL_HELP),
    global_: bool = typer.Option(False, "--global", help="configure ~/.claude/settings.json for all projects"),
    rollback: bool = typer.Option(False, "--rollback", help=ROLLBACK_HELP),
) -> None:
    """Point Claude Code (CLI and VS Code extension) at the gateway, per project, with backup."""
    from aiswap import configure as cfg  # noqa: PLC0415

    if project is None and not global_:
        console.print(
            "[yellow]choose --project <folder> (recommended) or --global. Globally, every Claude Code session goes "
            "through the gateway, which is slower than Claude Code using your plan directly.[/yellow]"
        )
        raise typer.Exit(2)
    target = project.resolve() if project else None
    if rollback:
        console.print(cfg.rollback_claude_code(target))
        return
    side = _side_model(small_model, model) if model else None
    console.print(cfg.configure_claude_code(_pools_for_config(), target, model, side))


@configure_app.command("opencode")
def configure_opencode(
    rollback: bool = typer.Option(False, "--rollback", help=ROLLBACK_HELP),
    small_model: str = typer.Option("auto", "--small-model", help=SMALL_HELP),
) -> None:
    """Add an 'aiswap' provider to your OpenCode config (backup first); every routable model is listed."""
    from aiswap import configure as cfg  # noqa: PLC0415

    if rollback:
        console.print(cfg.rollback_opencode())
        return
    side = _side_model(small_model, cfg.opencode_main_model())
    console.print(cfg.configure_opencode(_pools_for_config(), side))


@configure_app.command("continue")
def configure_continue(rollback: bool = typer.Option(False, "--rollback", help=ROLLBACK_HELP)) -> None:
    """Append a managed models block to ~/.continue/config.yaml (backup first)."""
    from aiswap import configure as cfg  # noqa: PLC0415

    console.print(cfg.rollback_continue() if rollback else cfg.configure_continue(_pools_for_config()))


@configure_app.command("vscode")
def configure_vscode() -> None:
    """Print the 30-second manual setup for Cline/Roo/Kilo (keys live in VS Code secret storage)."""
    from aiswap import configure as cfg  # noqa: PLC0415

    console.print(cfg.configure_vscode(_pools_for_config()))


@configure_app.command("all")
def configure_all(rollback: bool = typer.Option(False, "--rollback", help=ROLLBACK_HELP)) -> None:
    """Configure opencode and Continue (Claude Code is per project) + print manual steps; or roll back."""
    from aiswap import configure as cfg  # noqa: PLC0415

    pools = [] if rollback else _pools_for_config()
    side = None if rollback else _side_model("auto", cfg.opencode_main_model())
    for name in cfg.SAFE_ALL:
        try:
            result = cfg.ROLLBACKS[name]() if rollback else cfg.HANDLERS[name](pools, side)
            console.print(f"[green]• {result}[/green]")
        except Exception as exc:  # noqa: BLE001 — one tool failing must not block the rest
            console.print(f"[red]• {name}: {exc}[/red]")
    if not rollback:
        console.print(f"[yellow]• {cfg.HANDLERS['vscode'](pools)}[/yellow]")


@app.command()
def export(path: Path = typer.Argument(None)) -> None:  # noqa: B008
    """Export all non-secret config as JSON."""
    target = path or Path("aiswap-export.json")

    async def _export() -> dict[str, Any]:
        async with _sessionmaker()() as session:
            return await backup.export_config(session)

    target.write_text(json.dumps(asyncio.run(_export()), indent=2), encoding="utf-8")
    console.print(f"[green]exported to {target}[/green]")


@app.command("import")
def import_(path: Path) -> None:
    """Restore accounts, pools and caps from an export. Secrets are not in it: enter each key again."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        errors.print(f"cannot read {path}: {exc}", markup=False)
        raise typer.Exit(1) from None

    async def _import() -> backup.Restored:
        await aiswap_db.init_db(aiswap_db.get_engine())  # a restore may be the first command on a new PC
        async with _sessionmaker()() as session:
            result = await backup.import_config(session, data)
            await audit(session, "cli", "config.import", "config")
            await session.commit()
            return result

    try:
        result = asyncio.run(_import())
    except ValueError as exc:
        errors.print(str(exc), markup=False)
        raise typer.Exit(1) from None
    for account_id, label, state in result.added:
        note = " (disabled, as in the file)" if state == "disabled" else ""
        todo = f"`aiswap accounts edit {account_id} --new-key`"
        console.print(f"added #{account_id} {label}{note}: run {todo}", markup=False)
    if result.skipped:
        console.print(f"not restored, connect again on the dashboard: {', '.join(result.skipped)}", markup=False)
    if result.kept:
        console.print(f"left as they were: {', '.join(result.kept)}", markup=False)


async def _prepare_database() -> None:
    engine = aiswap_db.get_engine()
    await aiswap_db.init_db(engine)
    await engine.dispose()


def main() -> None:
    asyncio.run(_prepare_database())
    app()


if __name__ == "__main__":
    main()
