#!/usr/bin/env python3
"""Deterministic Asia/Shanghai time window calculation and validation."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
import re
from typing import Any
from zoneinfo import ZoneInfo

SHANGHAI = ZoneInfo("Asia/Shanghai")
DATE_ONLY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_aware_shanghai(value: Any, label: str = "timestamp") -> datetime:
    if not isinstance(value, str) or DATE_ONLY.fullmatch(value.strip()):
        raise ValueError(f"{label} must be an ISO-8601 timestamp with timezone")
    parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{label} must include explicit timezone")
    return parsed.astimezone(SHANGHAI)


def compute_daily_window(
    target_date: str,
    now_iso: str,
    *,
    prev_window_end: str | None,
) -> dict[str, Any]:
    """Compute a continuous daily window without inter-day gaps or overlaps.

    When the previous day's locked end timestamp is supplied (`prev_window_end`),
    today starts at that exact instant with `inclusive_start=False`, forming a
    half-open interval `(prev_end, now]`. Otherwise it defaults to `[yesterday 07:00, now]`.
    """
    target = date.fromisoformat(target_date)
    now = parse_aware_shanghai(now_iso, "now")
    if prev_window_end is not None:
        prev_end = parse_aware_shanghai(prev_window_end, "prev_window_end")
        if prev_end >= now:
            raise ValueError("prev_window_end must be strictly earlier than now")
        return {
            "start": prev_end.isoformat(),
            "end": now.isoformat(),
            "timezone": "Asia/Shanghai",
            "origin": "chained_prev_end",
            "inclusive_start": False,
        }

    default_start = datetime.combine(target - timedelta(days=1), time(7, 0, 0), tzinfo=SHANGHAI)
    if default_start >= now:
        raise ValueError("daily window start must be earlier than now")
    return {
        "start": default_start.isoformat(),
        "end": now.isoformat(),
        "timezone": "Asia/Shanghai",
        "origin": "default_0700",
        "inclusive_start": True,
    }


def rolling_week_dates(end_date: str) -> list[str]:
    end = date.fromisoformat(end_date)
    return [(end - timedelta(days=offset)).isoformat() for offset in range(6, -1, -1)]


def check_timestamp_in_window(value: Any, window: dict[str, Any], label: str) -> str | None:
    """Validate that a news event timestamp falls inside the locked window."""
    if not isinstance(value, str) or not value.strip():
        return f"{label}: missing published_at"
    start = parse_aware_shanghai(window["start"], "window.start")
    end = parse_aware_shanghai(window["end"], "window.end")
    inclusive = bool(window.get("inclusive_start", True))

    raw = value.strip()
    if DATE_ONLY.fullmatch(raw):
        try:
            day = date.fromisoformat(raw)
        except ValueError as exc:
            return f"{label}: invalid date {raw!r} ({exc})"
        lower = datetime.combine(day, time.min, tzinfo=SHANGHAI)
        upper = lower + timedelta(days=1)
        if upper <= start or lower > end:
            return f"{label}: date {raw} outside locked daily window"
        starts_ok = (lower >= start) if inclusive else (lower > start)
        if not starts_ok or upper > end:
            return (
                f"{label}: date-only {raw} overlaps window boundary; "
                "verify exact timestamp or move to watchlist instead of inventing midnight"
            )
        return None

    try:
        published = parse_aware_shanghai(raw, f"{label}.published_at")
    except ValueError as exc:
        return str(exc)

    in_start = (published >= start) if inclusive else (published > start)
    if not in_start or published > end:
        return f"{label}: published_at {published.isoformat()} outside locked daily window"
    return None
