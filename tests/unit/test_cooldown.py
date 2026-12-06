"""Cooldown parsing and monotonic expiry (AC-5, adversarial F12/F13)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from aiswap import cooldown


def test_parse_retry_after_delta():
    assert cooldown.parse_retry_after("30") == 30
    assert cooldown.parse_retry_after("  5 ") == 5
    assert cooldown.parse_retry_after("0") == 0


def test_parse_retry_after_http_date():
    future = datetime.now(UTC) + timedelta(seconds=90)
    value = future.strftime("%a, %d %b %Y %H:%M:%S GMT")
    parsed = cooldown.parse_retry_after(value)
    assert parsed is not None and 85 <= parsed <= 90
    past = datetime.now(UTC) - timedelta(seconds=10)
    assert cooldown.parse_retry_after(past.strftime("%a, %d %b %Y %H:%M:%S GMT")) == 0


def test_parse_retry_after_invalid():
    assert cooldown.parse_retry_after(None) is None
    assert cooldown.parse_retry_after("soon") is None


def test_header_map_provider_order():
    headers = {"retry-after": "12", "x-ratelimit-reset-requests": "999"}
    assert cooldown.cooldown_from_headers("openai", headers, 60) == (12, "retry-after")
    assert cooldown.cooldown_from_headers("unknownprov", headers, 60) == (12, "retry-after")


def test_header_map_falls_back_to_default():
    assert cooldown.cooldown_from_headers("openai", {}, 60) == (60, "default")
    assert cooldown.cooldown_from_headers("openai", {"x-unrelated": "1"}, 45) == (45, "default")


def test_monotonic_expiry():
    assert cooldown.is_expired(1000.0, 60, now_mono=1059.9) is False
    assert cooldown.is_expired(1000.0, 60, now_mono=1060.0) is True
    assert cooldown.remaining_s(1000.0, 60, now_mono=1030.0) == 30
    assert cooldown.remaining_s(1000.0, 60, now_mono=1100.0) == 0
