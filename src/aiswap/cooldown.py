"""Cooldown tracking: duration + monotonic clock, per-provider header parsing (F12/F13)."""

from __future__ import annotations

import re
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime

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
    left = duration_s - (now - started_mono)
    return max(0, int(left + 0.999))


def is_expired(started_mono: float, duration_s: int, now_mono: float | None = None) -> bool:
    now = time.monotonic() if now_mono is None else now_mono
    return (now - started_mono) >= duration_s
