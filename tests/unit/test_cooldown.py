"""Cooldown parsing and monotonic expiry (AC-5, adversarial F12/F13)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from aiswap import cooldown
from aiswap.cooldown import is_expired as _is_expired
from aiswap.cooldown import remaining_s as _remaining_s
from aiswap.cooldown import seconds_until_reset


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


def test_reset_with_date_and_zone_is_parsed():
    now = datetime(2026, 12, 6, 13, 0, tzinfo=UTC)  # 16:00 in Riyadh (UTC+3)
    seconds = seconds_until_reset("You've hit your weekly limit · resets Dec 9, 3am (Asia/Riyadh)", now)
    assert seconds == (2 * 24 + 11) * 3600  # Dec 9 03:00 Riyadh is 59 h after Dec 6 16:00


def test_reset_with_time_only_rolls_to_the_next_day():
    now = datetime(2026, 12, 6, 13, 0, tzinfo=UTC)
    assert seconds_until_reset("limit reached · resets 5:30pm (Asia/Riyadh)", now) == 90 * 60
    assert seconds_until_reset("resets 3pm (Asia/Riyadh)", now) == 23 * 3600


def test_reset_past_date_means_next_year_and_unknown_text_is_none():
    now = datetime(2026, 12, 6, 13, 0, tzinfo=UTC)
    assert seconds_until_reset("resets Jan 2, 1am (Asia/Riyadh)", now) == int(
        (datetime(2027, 1, 1, 22, 0, tzinfo=UTC) - now).total_seconds()
    )
    assert seconds_until_reset("Claude AI usage limit reached|1767000000", now) is None


def test_a_reboot_does_not_stretch_a_cooldown():
    # monotonic time restarted below the recorded start: the next request re-checks the account
    assert _is_expired(started_mono=50_000.0, duration_s=250_000, now_mono=120.0)
    assert _remaining_s(started_mono=50_000.0, duration_s=250_000, now_mono=120.0) == 0
    assert not _is_expired(started_mono=100.0, duration_s=600, now_mono=200.0)
