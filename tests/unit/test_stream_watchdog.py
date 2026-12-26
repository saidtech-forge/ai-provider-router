"""The stream watchdog: keep-alives while the model is quiet, and a real cut only when its time is up."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest

from aiswap import engine
from aiswap.config import Settings

SETTINGS = Settings(timeout_first_byte_s=1, timeout_idle_s=1)
BLANK = SimpleNamespace(choices=[], usage=None)  # a chunk without text


def _handle(source: AsyncIterator[Any]) -> engine.StreamHandle:
    return engine.StreamHandle(account=SimpleNamespace(), served_model="m", iterator=source)


async def test_a_quiet_upstream_gets_keepalives_and_its_wait_is_never_restarted():
    calls: list[str] = []

    async def source() -> AsyncIterator[Any]:
        calls.append("next")
        await asyncio.sleep(0.5)
        yield BLANK
        calls.append("done")

    handle = _handle(source())
    started = time.monotonic()

    first = await engine.next_chunk(handle, SETTINGS)

    assert first is engine.KEEPALIVE and time.monotonic() - started < 0.45
    chunk = await engine.next_chunk(handle, SETTINGS)
    assert chunk is BLANK and handle.first_byte_at is not None
    assert calls == ["next"]  # one __anext__() call, still running across the keep-alive


async def test_the_watchdog_cuts_a_dead_upstream_at_its_deadline_and_closes_it():
    closed: list[bool] = []

    async def source() -> AsyncIterator[Any]:
        try:
            await asyncio.sleep(30)
            yield "never"
        finally:
            closed.append(True)

    handle = _handle(source())
    started = time.monotonic()
    keepalives = 0
    with pytest.raises(engine.UpstreamError) as cut:
        while True:
            chunk = await engine.next_chunk(handle, SETTINGS)
            assert chunk is engine.KEEPALIVE
            keepalives += 1

    assert cut.value.reason == "first_byte" and 0.9 <= time.monotonic() - started <= 1.8
    assert keepalives in (2, 3)  # every third of the budget, until it runs out
    assert closed == [True]


async def test_the_idle_deadline_counts_from_the_last_chunk_not_from_the_last_keepalive():
    async def source() -> AsyncIterator[Any]:
        yield BLANK
        await asyncio.sleep(30)
        yield "never"

    handle = _handle(source())
    started = time.monotonic()
    first = await engine.next_chunk(handle, SETTINGS)

    assert first is BLANK
    with pytest.raises(engine.UpstreamError) as cut:
        while True:
            assert await engine.next_chunk(handle, SETTINGS) is engine.KEEPALIVE

    assert cut.value.reason == "idle" and time.monotonic() - started < 1.8


async def test_a_stream_that_ends_by_itself_is_not_an_interruption():
    async def source() -> AsyncIterator[Any]:
        yield BLANK

    handle = _handle(source())

    assert await engine.next_chunk(handle, SETTINGS) is BLANK
    assert await engine.next_chunk(handle, SETTINGS) is None
