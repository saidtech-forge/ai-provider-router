"""Claude plan usage as the CLI reports it (`rate_limit_event`: five-hour and seven-day windows).

Kept in memory per account: it refreshes on every plan request, so after a gateway restart it reads
"unknown" until the next one. Used to show usage on the dashboard, to rest an account until the exact
reset of a window it has used up, and to spread work toward the plan account with the most room.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Any

USAGE: dict[int, dict[str, Any]] = {}


def _iso(epoch: Any) -> str | None:
    return datetime.fromtimestamp(float(epoch), UTC).isoformat(timespec="seconds") if epoch else None


def record(account_id: int, info: dict[str, Any]) -> None:
    windows = {
        name: {
            "utilization": float(window.get("utilization") or 0.0),
            "resets_at": _iso(window.get("resetsAt")),
            "resets_epoch": float(window.get("resetsAt") or 0),
            "status": str(window.get("status") or "allowed"),
        }
        for name, window in (info.get("unifiedWindows") or {}).items()
        if isinstance(window, dict)
    }
    USAGE[account_id] = {
        "status": str(info.get("status") or "allowed"),
        "windows": windows,
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
    }


def utilization(account_id: int) -> float:
    """The fullest window, 0.0 when unknown."""
    windows = (USAGE.get(account_id) or {}).get("windows") or {}
    return max((w["utilization"] for w in windows.values()), default=0.0)


def seconds_until_reset_if_blocked(account_id: int) -> int | None:
    """When a window is used up, seconds until the last blocked window resets."""
    windows = (USAGE.get(account_id) or {}).get("windows") or {}
    blocked = [w["resets_epoch"] for w in windows.values() if w["status"] != "allowed" and w["resets_epoch"]]
    if not blocked:
        return None
    return max(0, int(max(blocked) - time.time()))


def view(account_id: int) -> dict[str, Any] | None:
    entry = USAGE.get(account_id)
    if entry is None:
        return None
    return {
        "status": entry["status"],
        "at": entry["at"],
        "windows": {
            name: {k: v for k, v in window.items() if k != "resets_epoch"} for name, window in entry["windows"].items()
        },
    }
