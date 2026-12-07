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
    "timeout_idle_s": 60,
    "cooldown_default_s": 60,
    "refresh_schedule_hours": 24,
    "proxy_token_hash": "",
    "plan_web_tools": True,  # Claude plan sessions may use Claude's own web search and fetch
}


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

    @staticmethod
    def _coerce(key: str, value: Any) -> Any:  # type: ignore[misc]  # noqa: PLR0911
        if key == "plan_web_tools":
            if isinstance(value, str):
                return value.strip().lower() in {"1", "true", "yes", "on"}
            return bool(value)
        if key == "port":
            return max(1, min(65535, int(value)))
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
