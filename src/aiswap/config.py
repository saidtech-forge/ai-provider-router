"""Typed settings on top of the DB k/v table (research R3, D5)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from aiswap.models import Setting

DEFAULTS: dict[str, Any] = {
    "port": 8787,
    "locale": "en",
    "retention_days": 90,
    "chain_depth": 5,
    "timeout_connect_s": 10,
    "timeout_first_byte_s": 60,
    # Longest silence allowed from a model that is still working. Some servers hold back a whole tool call
    # while they write it (measured on z.ai: a 9 KB edit arrived as one piece after 50 s of silence).
    "timeout_idle_s": 300,
    "cooldown_default_s": 60,
    "refresh_schedule_hours": 24,
    "proxy_token_hash": "",
    "plan_web_tools": True,  # Claude plan sessions may use Claude's own web search and fetch
    "cache_ttl_1h": True,  # Anthropic keys keep the prompt cache an hour, not five minutes (writes cost 2x, not 1.25x)
    "reuse_minutes": 10,  # an identical tool-less request inside this window gets the earlier answer back; 0 = off
    "small_model": "",  # model for side tasks such as titles and summaries; empty = the cheapest flat-rate one
    "paused": False,  # the owner paused the proxy from the tray; requests are refused until resumed
    "optimizer_enabled": False,  # context optimizer: clear old tool results / stale reasoning
    "optimizer_trigger_input_tokens": 40_000,
    "optimizer_keep_tool_uses": 5,
    "optimizer_clear_at_least_tokens": 5_000,
    "memory_enabled": False,  # local memory: store + recall across conversations (opt-in)
    "memory_extraction": False,  # auto-extract facts after turns through the serving API-key account (costs tokens)
    "memory_embedding": "",  # embedding model id, e.g. text-embedding-3-small; empty = keyword recall only
    "memory_retention_days": 0,  # 0 = keep everything
}

BOOL_SETTINGS = ("plan_web_tools", "cache_ttl_1h", "paused", "optimizer_enabled", "memory_enabled", "memory_extraction")


@dataclass(frozen=True)
class Settings:
    port: int = DEFAULTS["port"]
    locale: str = DEFAULTS["locale"]
    retention_days: int = DEFAULTS["retention_days"]
    chain_depth: int = DEFAULTS["chain_depth"]
    timeout_connect_s: int = DEFAULTS["timeout_connect_s"]
    timeout_first_byte_s: int = DEFAULTS["timeout_first_byte_s"]
    timeout_idle_s: int = DEFAULTS["timeout_idle_s"]
    cooldown_default_s: int = DEFAULTS["cooldown_default_s"]
    refresh_schedule_hours: int = DEFAULTS["refresh_schedule_hours"]
    proxy_token_hash: str = DEFAULTS["proxy_token_hash"]
    plan_web_tools: bool = DEFAULTS["plan_web_tools"]
    cache_ttl_1h: bool = DEFAULTS["cache_ttl_1h"]
    reuse_minutes: int = DEFAULTS["reuse_minutes"]
    small_model: str = DEFAULTS["small_model"]
    paused: bool = DEFAULTS["paused"]
    optimizer_enabled: bool = DEFAULTS["optimizer_enabled"]
    optimizer_trigger_input_tokens: int = DEFAULTS["optimizer_trigger_input_tokens"]
    optimizer_keep_tool_uses: int = DEFAULTS["optimizer_keep_tool_uses"]
    optimizer_clear_at_least_tokens: int = DEFAULTS["optimizer_clear_at_least_tokens"]
    memory_enabled: bool = DEFAULTS["memory_enabled"]
    memory_extraction: bool = DEFAULTS["memory_extraction"]
    memory_embedding: str = DEFAULTS["memory_embedding"]
    memory_retention_days: int = DEFAULTS["memory_retention_days"]

    @staticmethod
    def _coerce(key: str, value: Any) -> Any:  # type: ignore[misc]  # noqa: PLR0911
        if key in BOOL_SETTINGS:
            if isinstance(value, str):
                return value.strip().lower() in {"1", "true", "yes", "on"}
            return bool(value)
        if key == "port":
            return max(1, min(65535, int(value)))
        if key == "reuse_minutes":
            return max(0, int(value))
        if key == "small_model":
            return str(value).strip()[:128]
        if key in {
            "retention_days",
            "chain_depth",
            "timeout_connect_s",
            "timeout_first_byte_s",
            "timeout_idle_s",
            "cooldown_default_s",
            "refresh_schedule_hours",
        }:
            return max(1, int(value))
        if key == "locale":
            return str(value) if str(value) in {"en", "ar"} else "en"
        return str(value)

    @classmethod
    async def load(cls, session: AsyncSession) -> Settings:
        rows = (await session.execute(_all_settings_query())).all()
        stored = {k: json.loads(v) for k, v in rows}
        fields = {}
        for key, default in DEFAULTS.items():
            raw = stored.get(key, default)
            try:
                fields[key] = cls._coerce(key, raw)
            except (TypeError, ValueError):
                fields[key] = default
        return cls(**fields)


def _all_settings_query() -> Any:
    from sqlalchemy import select  # noqa: PLC0415

    return select(Setting.key, Setting.value)


async def set_setting(session: AsyncSession, key: str, value: Any) -> None:  # noqa: ARG001
    if key not in DEFAULTS:
        msg = f"unknown setting: {key}"
        raise KeyError(msg)
    coerced = Settings._coerce(key, value)
    await session.merge(Setting(key=key, value=json.dumps(coerced)))
