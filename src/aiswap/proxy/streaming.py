"""Chain orchestration: attempts, failover boundary, ledger + notifications (FR-002/003/004/010)."""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from typing import Any

from fastapi import Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from aiswap import catalog, engine, ledger, router, secrets
from aiswap.answers import (
    Answer,
    AnswerCache,
    chunk_to_dict,
    chunks_from_completion,
    completion_from_chunks,
    replay,
    reuse_key,
)
from aiswap.config import Settings, set_setting
from aiswap.models import Account, CatalogEntry
from aiswap.notifier import notify, swap_notification
from aiswap.proxy.errors import ProtocolErrors
from aiswap.proxy.translate import SSE_KEEPALIVE, adapter_for, choice_finish, response_to_anthropic_message

COOLDOWN_REASONS = {"rate_limit", "quota", "timeout", "first_byte"}
REUSED_HEADERS = {"cache-control": "no-cache", "x-aiswap-reused": "hit"}
_LONG_CACHE_NOTED = False  # the provider's refusal of the hour-long marker was written down and announced


class GatewayError(Exception):
    def __init__(self, response: JSONResponse) -> None:
        self.response = response
        super().__init__("gateway error")


@dataclass
class RequestMeta:
    protocol: str
    client_label: str
    request_id: str


PRICE_FIELDS = ("price_in_micros", "price_out_micros")


async def _dearest_prices(session: AsyncSession, key: str) -> ledger.Prices:
    """Stand-in for a model with no price of its own: the account's dearest known price of each kind."""
    listed = select(CatalogEntry).where(CatalogEntry.provider == key, CatalogEntry.status != "retired")
    rows = (await session.execute(listed)).scalars().all()
    if not any(row.price_in_micros is not None for row in rows):
        return ledger.Prices()
    dearest = {field: max(getattr(row, field) or 0 for row in rows) for field in PRICE_FIELDS}
    return ledger.Prices(dearest["price_in_micros"], dearest["price_out_micros"], assumed=True)


async def prices_for(session: AsyncSession, account: Account, served_model: str) -> ledger.Prices:
    """What the account is charged for the model. A pay-per-token account's model with no known price is
    counted at the account's dearest known price, so a spend cap still sees it (a flat plan has no per-token
    price to stand in)."""
    key = catalog.catalog_key(account)
    entry = await session.get(CatalogEntry, (key, served_model.split("/", 1)[-1]))
    if entry is not None and entry.price_in_micros is not None:
        return ledger.Prices(
            entry.price_in_micros, entry.price_out_micros, entry.cache_read_price_micros, entry.cache_write_price_micros
        )
    if account.kind == "oauth_subscription":
        return ledger.Prices()
    return await _dearest_prices(session, key)


def cost_of(prices: ledger.Prices, usage: dict[str, int]) -> int:
    return ledger.compute_cost_micros(
        prices,
        usage.get("tokens_in", 0),
        usage.get("tokens_out", 0),
        usage.get("cache_read", 0),
        usage.get("cache_write", 0),
        usage.get("cache_write_1h", 0),
    )


class ChainRunner:
    def __init__(
        self,
        session_factory: async_sessionmaker,
        settings: Settings,
        meta: RequestMeta,
        reuse: AnswerCache | None = None,
        state: Any = None,
    ) -> None:
        self.session_factory = session_factory
        self.settings = settings
        self.meta = meta
        self.reuse = reuse
        self.state = state
        self.errors = ProtocolErrors(meta.protocol)

    async def _memory_block(self, payload: dict[str, Any]) -> str:
        """The recall block for this request; empty unless memory is on."""
        from aiswap import memory as memory_mod  # noqa: PLC0415

        system = next(
            (
                memory_mod._text_of(m.get("content"))
                for m in payload.get("messages", [])
                if m.get("role") in {"system", "developer"}
            ),
            "",
        )
        return await memory_mod.inject_block(self.session_factory, self.settings, self.meta.client_label, system)

    def _maybe_extract(
        self,
        session: Any,
        account: Any,
        api_key: str,
        model: str,
        attempt: dict[str, Any],
        response: Any,
        stream_text: str = "",
    ) -> None:
        """One background extraction after a completed turn; best-effort, API-key accounts only."""
        from aiswap import memory as memory_mod  # noqa: PLC0415

        if not (self.settings.memory_enabled and self.settings.memory_extraction):
            return
        text = stream_text or engine.response_text(response) if response is not None else stream_text
        if not text:
            return
        user_text = memory_mod._text_of(
            next((m.get("content") for m in reversed(attempt.get("messages", [])) if m.get("role") == "user"), "")
        )
        system_text = memory_mod._text_of(
            next((m.get("content") for m in attempt.get("messages", []) if m.get("role") == "system"), "")
        )
        memory_mod.queue_extraction(
            self.session_factory,
            self.settings,
            account,
            api_key,
            model,
            system_text,
            f"User: {user_text[:2000]}\n\nAssistant: {text[:2000]}",
        )

    async def _api_key_for(self, session: AsyncSession, account: Account) -> str | None:
        import json as _json  # noqa: PLC0415

        if engine.uses_claude_cli(account):
            return "claude-cli"  # the CLI holds its own login; nothing to read here
        if engine.uses_codex_cli(account):
            return "codex-cli"  # the CLI holds its own login; nothing to read here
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

    def _reuse_key(self, payload: dict[str, Any]) -> str | None:
        return reuse_key(payload) if self.reuse is not None and self.settings.reuse_minutes else None

    async def _note_long_cache_refusal(self, session: AsyncSession) -> None:
        """The provider turned the hour-long cache marker down and the call was made without it: keep the
        marker off for good, show it in Settings and say so, once."""
        global _LONG_CACHE_NOTED  # noqa: PLW0603
        if not engine.LONG_CACHE_REFUSED or _LONG_CACHE_NOTED:
            return
        _LONG_CACHE_NOTED = True
        await set_setting(session, "cache_ttl_1h", False)
        if self.state is not None:
            self.state.settings = replace(self.state.settings, cache_ttl_1h=False)
        await notify(
            session,
            "system",
            "1-hour prompt cache switched off",
            "The provider refused the hour-long cache marker, so requests use the five-minute cache again. "
            "The setting is off under Settings.",
        )

    async def _spend_cap_hit(
        self, session: AsyncSession, account: Account, payload: dict[str, Any], model: str
    ) -> str | None:
        """The dollar cap this request's input would use up, or None when it fits or the account has none.

        A cap is otherwise checked between requests, so one huge prompt could still overshoot it.
        """
        headroom = await ledger.usd_cap_headroom(session, account.id)
        if headroom is None:
            return None
        kind, left = headroom
        prices = await prices_for(session, account, engine.resolve_served_model(account, model))
        projected = ledger.compute_cost_micros(prices, engine.estimate_tokens_in(payload.get("messages", [])), 0)
        return kind if projected >= left else None

    def _remember(
        self,
        key: str | None,
        data: dict[str, Any],
        chunks: list[dict[str, Any]],
        usage: dict[str, int],
        account_id: int,
        served_model: str,
        latency_ms: int,
        estimated: bool,
    ) -> None:
        """Keep a complete answer for the next identical request (a truncated one gets a fresh try)."""
        if key is None or self.reuse is None or (data.get("choices") or [{}])[0].get("finish_reason") != "stop":
            return
        plain = json.loads(json.dumps(data, ensure_ascii=False, default=str))
        answer = Answer(plain, chunks, usage, estimated, account_id, served_model, latency_ms)
        self.reuse.put(key, answer, self.settings.reuse_minutes * 60)

    async def reusable(self, payload: dict[str, Any]) -> Answer | None:
        """The earlier answer to this exact request, when reuse is on and it is still fresh."""
        if self.reuse is None or not self.settings.reuse_minutes:
            return None
        key = reuse_key(payload)
        return self.reuse.get(key) if key else None

    async def _record_reused(self, answer: Answer, model: str) -> None:
        session = self.session_factory()
        try:
            if await session.get(Account, answer.account_id) is None:
                return
            await ledger.record_usage(
                session,
                request_id=self.meta.request_id,
                account_id=answer.account_id,
                pool=model,
                requested_model=model,
                served_model=answer.served_model,
                tokens_in=0,
                tokens_out=0,
                cost_micros=0,
                latency_ms=0,
                status="reused",
                estimated=False,
                attempt_count=0,
                failover_chain=[],
                client_label=self.meta.client_label,
            )
            await session.commit()
        finally:
            await session.close()

    async def reused(self, answer: Answer, payload: dict[str, Any]) -> dict[str, Any]:
        model = str(payload.get("model", ""))
        await self._record_reused(answer, model)
        if self.meta.protocol == "anthropic":
            return response_to_anthropic_message(replay(answer.data), model, answer.usage)
        tokens_in, tokens_out = answer.usage.get("tokens_in", 0), answer.usage.get("tokens_out", 0)
        counted = {"prompt_tokens": tokens_in, "completion_tokens": tokens_out, "total_tokens": tokens_in + tokens_out}
        return {**answer.data, "model": model, "usage": answer.data.get("usage") or counted}

    async def reused_stream(self, answer: Answer, payload: dict[str, Any]) -> AsyncIterator[str]:
        model = str(payload.get("model", ""))
        adapter = adapter_for(self.meta.protocol, model)
        await self._record_reused(answer, model)
        for line in adapter.first_events():
            yield line
        for chunk in answer.chunks:
            for line in adapter.feed(replay(chunk)):
                yield line
        for line in adapter.final_events(answer.usage, estimated=answer.estimated):
            yield line

    async def non_stream(self, payload: dict[str, Any]) -> dict[str, Any]:
        model = str(payload.get("model", ""))
        reuse_key_ = self._reuse_key(payload)
        session = self.session_factory()
        try:
            await router.expire_cooldowns(session)
            entries = await router.resolve_pool(session, model)
            tried_ids: set[int] = set()
            chain_labels: list[str] = []
            reasons: list[str] = []
            preferred_label = await self._preferred_label(session, entries)
            memory_block = await self._memory_block(payload)
            while len(tried_ids) < self.settings.chain_depth:
                account = await router.pick_account(session, entries, tried_ids, self.settings)
                if account is None:
                    break
                tried_ids.add(account.id)
                chain_labels.append(account.label)
                entry = next((e for e in entries if e.account_id == account.id), None)
                attempt_model = (getattr(entry, "model_id", None) or model)
                attempt = payload if attempt_model == model else {**payload, "model": attempt_model}
                if self.settings.optimizer_enabled:  # never on a relay-matched conversation
                    from aiswap import optimizer  # noqa: PLC0415

                    optimizer.optimize_payload(
                        attempt,
                        enabled=True,
                        trigger_input_tokens=self.settings.optimizer_trigger_input_tokens,
                        keep_tool_uses=self.settings.optimizer_keep_tool_uses,
                        keep_thinking_turns=1,
                        clear_at_least_tokens=self.settings.optimizer_clear_at_least_tokens,
                    )
                api_key = await self._api_key_for(session, account)
                if api_key is None:
                    reasons.append(f"{account.label}: missing credential")
                    continue
                cap = await self._spend_cap_hit(session, account, attempt, attempt_model)
                if cap is not None:
                    reasons.append(f"{account.label}: {cap} cap")
                    continue
                try:
                    response, usage = await engine.complete_non_stream(
                        account, api_key, attempt, self.settings, memory_block
                    )
                    await self._note_long_cache_refusal(session)
                    self._maybe_extract(session, account, api_key, attempt_model, attempt, response)
                except engine.UpstreamError as exc:
                    reasons.append(f"{account.label}: {exc.reason}")
                    await router.record_failure(
                        session, account, account.provider, exc.headers, self.settings, exc.reason
                    )
                    continue
                served_model = engine.resolve_served_model(account, attempt_model)
                latency = usage.pop("_latency_ms", 0)
                estimated = bool(usage.pop("estimated", False))
                prices = await prices_for(session, account, served_model)
                cost = cost_of(prices, usage)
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
                    estimated=estimated or prices.assumed,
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
                data = self._shape_response(response, model, usage, account)
                self._remember(
                    reuse_key_, data, chunks_from_completion(data), usage, account.id, served_model, latency, estimated
                )
                return data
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
        reuse_key_ = self._reuse_key(payload)
        session = self.session_factory()
        adapter = adapter_for(self.meta.protocol, model)
        collected: list[dict[str, Any]] = []
        try:
            await router.expire_cooldowns(session)
            entries = await router.resolve_pool(session, model)
            tried_ids: set[int] = set()
            chain_labels: list[str] = []
            reasons: list[str] = []
            preferred_label = await self._preferred_label(session, entries)
            memory_block = await self._memory_block(payload)
            started = time.monotonic()
            handle: engine.StreamHandle | None = None
            while len(tried_ids) < self.settings.chain_depth:
                account = await router.pick_account(session, entries, tried_ids, self.settings)
                if account is None:
                    break
                tried_ids.add(account.id)
                chain_labels.append(account.label)
                entry = next((e for e in entries if e.account_id == account.id), None)
                attempt_model = (getattr(entry, "model_id", None) or model)
                attempt = payload if attempt_model == model else {**payload, "model": attempt_model}
                if self.settings.optimizer_enabled:  # never on a relay-matched conversation
                    from aiswap import optimizer  # noqa: PLC0415

                    optimizer.optimize_payload(
                        attempt,
                        enabled=True,
                        trigger_input_tokens=self.settings.optimizer_trigger_input_tokens,
                        keep_tool_uses=self.settings.optimizer_keep_tool_uses,
                        keep_thinking_turns=1,
                        clear_at_least_tokens=self.settings.optimizer_clear_at_least_tokens,
                    )
                api_key = await self._api_key_for(session, account)
                if api_key is None:
                    reasons.append(f"{account.label}: missing credential")
                    continue
                cap = await self._spend_cap_hit(session, account, attempt, attempt_model)
                if cap is not None:
                    reasons.append(f"{account.label}: {cap} cap")
                    continue
                try:
                    handle = await engine.open_stream(account, api_key, attempt, self.settings, memory_block)
                    await self._note_long_cache_refusal(session)
                except engine.UpstreamError as exc:
                    reasons.append(f"{account.label}: {exc.reason}")
                    await router.record_failure(
                        session, account, account.provider, exc.headers, self.settings, exc.reason
                    )
                    continue

                # ---- committed from here: no more failover (FR-003) ----
                sent_first = False
                finished = False
                usage: dict[str, int] | None = None
                interrupted: str | None = None
                stream_text: list[str] = []
                try:
                    while True:
                        try:
                            chunk = await engine.next_chunk(handle, self.settings)
                        except engine.UpstreamError as exc:
                            if finished and exc.reason == "idle":
                                chunk = None  # the answer is complete; the upstream only failed to say goodbye
                            else:
                                raise
                        if chunk is None:
                            break  # natural end of upstream stream
                        if chunk is engine.KEEPALIVE:
                            yield SSE_KEEPALIVE
                            continue
                        if not sent_first:
                            for line in adapter.first_events():
                                yield line
                            sent_first = True
                        for line in adapter.feed(chunk):
                            yield line
                        stream_text.append(engine.extract_text(chunk))
                        if reuse_key_ is not None:
                            collected.append(chunk_to_dict(chunk))
                        finished = finished or bool(choice_finish(chunk))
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
                    estimated_usage = {
                        "tokens_in": engine.estimate_tokens_in(payload.get("messages", [])),
                        "tokens_out": engine.estimate_tokens_from_chars(handle.chars_out),
                        "cache_read": 0,
                        "cache_write": 0,
                    }
                    served_model = engine.resolve_served_model(account, model)
                    prices = await prices_for(session, account, served_model)
                    cost = cost_of(prices, estimated_usage)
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
                    # The row goes to the ledger before the error goes to the client: a client that hangs up on
                    # the error must not take the record with it.
                    for line in adapter.terminal_error_events(interrupted):
                        yield line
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
                cost = cost_of(prices, final_usage)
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
                    estimated=usage is None or prices.assumed,
                    attempt_count=len(tried_ids),
                    failover_chain=chain_labels,
                    client_label=self.meta.client_label,
                )
                if len(tried_ids) > 1:
                    await swap_notification(
                        session, preferred_label or chain_labels[0], account.label, "; ".join(reasons), model
                    )
                await session.commit()
                if reuse_key_ is not None:
                    self._remember(
                        reuse_key_,
                        completion_from_chunks(collected, model),
                        collected,
                        final_usage,
                        account.id,
                        served_model,
                        int((time.monotonic() - started) * 1000),
                        usage is None,
                    )
                self._maybe_extract(session, account, api_key, attempt_model, attempt, None, "".join(stream_text))
                return
            # exhausted before first byte: protocol-correct terminal error stream
            await self._notify_exhausted(session, model, chain_labels, reasons)
            await session.commit()
            for line in adapter.terminal_error_events("; ".join(reasons) or "no eligible account"):
                yield line
        finally:
            if handle is not None:
                await engine.abort_stream(handle)  # a client that hung up must not leave the upstream waiting
            await session.close()


def reuse_allowed(request: Request) -> bool:
    """A caller may opt out per request, as with any HTTP cache: `Cache-Control: no-cache` or `x-aiswap-no-reuse`."""
    return "x-aiswap-no-reuse" not in request.headers and request.headers.get("cache-control") != "no-cache"


async def reused_response(
    runner: ChainRunner, answer: Answer, payload: dict[str, Any], *, stream: bool = False
) -> Response:
    if payload.get("stream") or stream:
        return StreamingResponse(
            runner.reused_stream(answer, payload), media_type="text/event-stream", headers=REUSED_HEADERS
        )
    return JSONResponse(content=await runner.reused(answer, payload), headers=REUSED_HEADERS)


def _served(account: Account, payload: dict[str, Any]) -> str:
    return engine.resolve_served_model(account, str(payload.get("model", "")))


def parse_failover_chain(raw: str) -> list[str]:
    return json.loads(raw)
