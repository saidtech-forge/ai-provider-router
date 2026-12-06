"""Cooldown tracking: duration + monotonic clock, per-provider header parsing (F12/F13)."""

from __future__ import annotations

import re
import time
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_SECONDS_RE = re.compile(r"^\s*(\d+)\s*$")

# An account with no balance stays out of the chain this long, then the next request retries it.
BILLING_COOLDOWN_S = 1800

# Per-provider header candidates, first match wins (adversarial F13).
HEADER_MAP: dict[str, list[str]] = {
    "openai": ["retry-after", "x-ratelimit-reset-requests", "x-ratelimit-reset-tokens"],
    "anthropic": ["retry-after", "anthropic-ratelimit-unified-reset"],
    "gemini": ["retry-after"],
    "default": ["retry-after"],
}


def parse_retry_after(value: str | None) -> int | None:
    """Parse Retry-After as delta-seconds or HTTP-date; return seconds or None."""
    if not value:
        return None
    m = _SECONDS_RE.match(value)
    if m:
        return max(0, int(m.group(1)))
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    delta = (when - datetime.now(UTC)).total_seconds()
    return max(0, int(delta)) if delta > 0 else 0


def cooldown_from_headers(
    provider: str, headers: dict[str, str], default_s: int
) -> tuple[int, str]:
    """Return (duration_s, header_source). Falls back to (default_s, 'default')."""
    names = HEADER_MAP.get(provider.lower(), HEADER_MAP["default"])
    lowered = {k.lower(): v for k, v in headers.items()}
    for name in names:
        if name in lowered:
            parsed = parse_retry_after(lowered[name])
            if parsed is not None:
                return parsed, name
    return default_s, "default"


def remaining_s(started_mono: float, duration_s: int, now_mono: float | None = None) -> int:
    now = time.monotonic() if now_mono is None else now_mono
    if now < started_mono:  # the machine rebooted: elapsed time is unknown, so let the next request re-check
        return 0
    left = duration_s - (now - started_mono)
    return max(0, int(left + 0.999))


def is_expired(started_mono: float, duration_s: int, now_mono: float | None = None) -> bool:
    now = time.monotonic() if now_mono is None else now_mono
    return now < started_mono or (now - started_mono) >= duration_s


_RESET_RE = re.compile(
    r"resets\s+(?:(?P<month>[A-Za-z]{3,9})\s+(?P<day>\d{1,2}),?\s+)?"
    r"(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<ampm>am|pm)"
    r"(?:\s*\((?P<tz>[A-Za-z_]+/[A-Za-z_/]+)\))?",
    re.IGNORECASE,
)


def seconds_until_reset(message: str, now: datetime | None = None) -> int | None:
    """Seconds until a limit message's stated reset, e.g. 'resets Dec 9, 3am (Asia/Riyadh)' or 'resets 5:30pm'."""
    match = _RESET_RE.search(message)
    if match is None:
        return None
    try:
        zone: Any = ZoneInfo(match["tz"]) if match["tz"] else None
    except ZoneInfoNotFoundError:
        zone = None
    current = (now or datetime.now(UTC)).astimezone(zone)  # no zone given: the machine's local time
    hour = int(match["hour"]) % 12 + (12 if match["ampm"].lower() == "pm" else 0)
    minute = int(match["minute"] or 0)
    target = current.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if match["month"]:
        try:
            month = datetime.strptime(match["month"][:3], "%b").month
        except ValueError:
            return None
        target = target.replace(month=month, day=int(match["day"]))
        if target <= current:
            target = target.replace(year=target.year + 1)
    elif target <= current:
        target += timedelta(days=1)
    return int((target - current).total_seconds())
