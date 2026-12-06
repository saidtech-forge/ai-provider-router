"""Chain orchestration: attempts, failover boundary, ledger + notifications (FR-002/003/004/010)."""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from aiswap import catalog, engine, ledger, router, secrets
from aiswap.config import Settings
from aiswap.models import Account, CatalogEntry
from aiswap.notifier import swap_notification
from aiswap.proxy.errors import ProtocolErrors
from aiswap.proxy.translate import adapter_for, response_to_anthropic_message

COOLDOWN_REASONS = {"rate_limit", "quota", "timeout", "first_byte"}


class GatewayError(Exception):
    def __init__(self, response: JSONResponse) -> None:
        self.response = response
        super().__init__("gateway error")


@dataclass
class RequestMeta:
    protocol: str
    client_label: str
    request_id: str


async def prices_for(session: AsyncSession, account: Account, served_model: str) -> ledger.Prices:
    model_id = served_model.split("/", 1)[-1]
    entry = await session.get(CatalogEntry, (catalog.catalog_key(account), model_id))
    if entry is None:
        return ledger.Prices()
    return ledger.Prices(
        tokens_in=entry.price_in_micros,
        tokens_out=entry.price_out_micros,
        cache_read=entry.cache_read_price_micros,
        cache_write=entry.cache_write_price_micros,
    )


class ChainRunner:
    def __init__(
        self,
        session_factory: async_sessionmaker,
        settings: Settings,
        meta: RequestMeta,
    ) -> None:
        self.session_factory = session_factory
        self.settings = settings
        self.meta = meta
        self.errors = ProtocolErrors(meta.protocol)

    async def _api_key_for(self, session: AsyncSession, account: Account) -> str | None:
        import json as _json  # noqa: PLC0415

        if engine.uses_claude_cli(account):
            return "claude-cli"  # the CLI holds its own login; nothing to read here
        if engine.uses_chatgpt(account):
            from aiswap import chatgpt  # noqa: PLC0415
            from aiswap.notifier import notify  # noqa: PLC0415

            try:
                return await chatgpt.access_token(account)
            except chatgpt.LoginRequired:
                account.state = "token_expired"
                account.disabled_reason = "sign in again"
                await notify(
                    session,
                    "system",
                    f"{account.label}: sign in again",
                    "The ChatGPT session can no longer be renewed. Reconnect it under Subscriptions.",
                )
                return None
            except engine.UpstreamError:
                return None
        refs = _json.loads(account.secret_refs)
        key_ref = refs.get("api_key")
        if key_ref is None:
            return None
        return secrets.get_secret(key_ref)

    async def non_stream(self, payload: dict[str, Any]) -> dict[str, Any]:
        model = str(payload.get("model", ""))
        session = self.session_factory()
        try:
            await router.expire_cooldowns(session)
            entries = await router.resolve_pool(session, model)
            tried_ids: set[int] = set()
            chain_labels: list[str] = []
            reasons: list[str] = []
            preferred_label = await self._preferred_label(session, entries)
            while len(tried_ids) < self.settings.chain_depth:
                account = await router.pick_account(session, entries, tried_ids, self.settings)
                if account is None:
                    break
                tried_ids.add(account.id)
                chain_labels.append(account.label)
                api_key = await self._api_key_for(session, account)
                if api_key is None:
                    reasons.append(f"{account.label}: missing credential")
                    continue
                try:
                    response, usage = await engine.complete_non_stream(
                        account, api_key, payload, self.settings
                    )
                except engine.UpstreamError as exc:
                    reasons.append(f"{account.label}: {exc.reason}")
                    await router.record_failure(
                        session, account, account.provider, exc.headers, self.settings, exc.reason
                    )
                    continue
                served_model = engine.resolve_served_model(account, model)
                latency = usage.pop("_latency_ms", 0)
                estimated = bool(usage.pop("estimated", False))
                prices = await prices_for(session, account, served_model)
                cost = ledger.compute_cost_micros(
                    prices,
                    usage.get("tokens_in", 0),
                    usage.get("tokens_out", 0),
                    usage.get("cache_read", 0),
                    usage.get("cache_write", 0),
                )
                await ledger.record_usage(
                    session,
                    request_id=self.meta.request_id,
                    account_id=account.id,
                    pool=model,
                    requested_model=model,
                    served_model=served_model,
                    tokens_in=usage.get("tokens_in", 0),
                    tokens_out=usage.get("tokens_out", 0),
                    cost_micros=cost,
                    latency_ms=latency,
                    status="ok",
                    estimated=estimated,
                    attempt_count=len(tried_ids),
                    failover_chain=chain_labels,
                    client_label=self.meta.client_label,
                    cache_read_tokens=usage.get("cache_read", 0),
                    cache_write_tokens=usage.get("cache_write", 0),
                )
                if len(tried_ids) > 1:
                    await swap_notification(
                        session, preferred_label or chain_labels[0], account.label, "; ".join(reasons), model
                    )
                await session.commit()
                return self._shape_response(response, model, usage, account)
            await self._notify_exhausted(session, model, chain_labels, reasons)
            await session.commit()
            raise GatewayError(
                self.errors.chain_exhausted(chain_labels or ["(none)"], reasons or ["no eligible account"])
            )
        finally:
            await session.close()

    def _shape_response(
        self, response: Any, model: str, usage: dict[str, int], account: Account
    ) -> dict[str, Any]:
        if self.meta.protocol == "anthropic":
            return response_to_anthropic_message(response, model, usage)
        data = response.model_dump() if hasattr(response, "model_dump") else dict(response)
        data["model"] = model
        return data

    async def _preferred_label(self, session: AsyncSession, entries: list[Any]) -> str | None:
        from aiswap.models import Account as Acc  # noqa: PLC0415

        if not entries:
            return None
        account = await session.get(Acc, entries[0].account_id)
        return account.label if account else None

    async def _notify_exhausted(
        self, session: AsyncSession, model: str, chain: list[str], reasons: list[str]
    ) -> None:
        from aiswap.notifier import notify  # noqa: PLC0415

        await notify(
            session,
            kind="system",
            title=f"{model}: every account failed",
            detail="; ".join(f"{label}: {reason}" for label, reason in zip(chain, reasons, strict=False)),
        )

    async def stream(self, payload: dict[str, Any]) -> AsyncIterator[str]:
        model = str(payload.get("model", ""))
        session = self.session_factory()
        adapter = adapter_for(self.meta.protocol, model)
        try:
            await router.expire_cooldowns(session)
            entries = await router.resolve_pool(session, model)
            tried_ids: set[int] = set()
            chain_labels: list[str] = []
            reasons: list[str] = []
            preferred_label = await self._preferred_label(session, entries)
            started = time.monotonic()
            while len(tried_ids) < self.settings.chain_depth:
                account = await router.pick_account(session, entries, tried_ids, self.settings)
                if account is None:
                    break
                tried_ids.add(account.id)
                chain_labels.append(account.label)
                api_key = await self._api_key_for(session, account)
                if api_key is None:
                    reasons.append(f"{account.label}: missing credential")
                    continue
                try:
                    handle = await engine.open_stream(account, api_key, payload, self.settings)
                except engine.UpstreamError as exc:
                    reasons.append(f"{account.label}: {exc.reason}")
                    await router.record_failure(
                        session, account, account.provider, exc.headers, self.settings, exc.reason
                    )
                    continue

                # ---- committed from here: no more failover (FR-003) ----
                sent_first = False
                usage: dict[str, int] | None = None
                interrupted: str | None = None
                try:
                    while True:
                        chunk = await engine.next_chunk(handle, self.settings)
                        if chunk is None:
                            break  # natural end of upstream stream
                        if not sent_first:
                            for line in adapter.first_events():
                                yield line
                            sent_first = True
                        for line in adapter.feed(chunk):
                            yield line
                        chunk_usage = getattr(chunk, "usage", None)
                        if chunk_usage is not None and int(getattr(chunk_usage, "total_tokens", 0) or 0):
                            usage = engine.usage_from_response(chunk)
                except engine.UpstreamError as exc:
                    interrupted = exc.reason
                    if not sent_first:
                        reasons.append(f"{account.label}: {exc.reason}")
                        await router.record_failure(
                            session, account, account.provider, exc.headers, self.settings, exc.reason
                        )
                        continue
                    for line in adapter.terminal_error_events(interrupted):
                        yield line
                    estimated_usage = {
                        "tokens_in": engine.estimate_tokens_in(payload.get("messages", [])),
                        "tokens_out": engine.estimate_tokens_from_chars(handle.chars_out),
                        "cache_read": 0,
                        "cache_write": 0,
                    }
                    served_model = engine.resolve_served_model(account, model)
                    prices = await prices_for(session, account, served_model)
                    cost = ledger.compute_cost_micros(
                        prices,
                        estimated_usage["tokens_in"],
                        estimated_usage["tokens_out"],
                    )
                    await ledger.record_usage(
                        session,
                        request_id=self.meta.request_id,
                        account_id=account.id,
                        pool=model,
                        requested_model=model,
                        served_model=served_model,
                        tokens_in=estimated_usage["tokens_in"],
                        tokens_out=estimated_usage["tokens_out"],
                        cost_micros=cost,
                        latency_ms=int((time.monotonic() - started) * 1000),
                        status="partial",
                        estimated=True,
                        attempt_count=len(tried_ids),
                        failover_chain=chain_labels,
                        client_label=self.meta.client_label,
                    )
                    if len(tried_ids) > 1:
                        await swap_notification(
                            session,
                            preferred_label or chain_labels[0],
                            account.label,
                            "; ".join(reasons) + f" (partial: {interrupted})",
                            model,
                        )
                    await session.commit()
                    return

                for line in adapter.final_events(usage, estimated=usage is None):
                    yield line
                served_model = engine.resolve_served_model(account, model)
                final_usage = usage or {
                    "tokens_in": engine.estimate_tokens_in(payload.get("messages", [])),
                    "tokens_out": engine.estimate_tokens_from_chars(handle.chars_out),
                    "cache_read": 0,
                    "cache_write": 0,
                }
                prices = await prices_for(session, account, served_model)
                cost = ledger.compute_cost_micros(
                    prices,
                    final_usage.get("tokens_in", 0),
                    final_usage.get("tokens_out", 0),
                    final_usage.get("cache_read", 0),
                    final_usage.get("cache_write", 0),
                )
                await ledger.record_usage(
                    session,
                    request_id=self.meta.request_id,
                    account_id=account.id,
                    pool=model,
                    requested_model=model,
                    served_model=served_model,
                    tokens_in=final_usage.get("tokens_in", 0),
                    tokens_out=final_usage.get("tokens_out", 0),
                    cost_micros=cost,
                    latency_ms=int((time.monotonic() - started) * 1000),
                    status="ok",
                    estimated=usage is None,
                    attempt_count=len(tried_ids),
                    failover_chain=chain_labels,
                    client_label=self.meta.client_label,
                )
                if len(tried_ids) > 1:
                    await swap_notification(
                        session, preferred_label or chain_labels[0], account.label, "; ".join(reasons), model
                    )
                await session.commit()
                return
            # exhausted before first byte: protocol-correct terminal error stream
            await self._notify_exhausted(session, model, chain_labels, reasons)
            await session.commit()
            for line in adapter.terminal_error_events("no eligible account"):
                yield line
        finally:
            await session.close()


def _served(account: Account, payload: dict[str, Any]) -> str:
    return engine.resolve_served_model(account, str(payload.get("model", "")))


def parse_failover_chain(raw: str) -> list[str]:
    return json.loads(raw)
