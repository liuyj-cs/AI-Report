import pytest

from time_window import check_timestamp_in_window, compute_daily_window, rolling_week_dates


def test_chained_prev_end_eliminates_gap_and_overlap():
    w = compute_daily_window(
        "2026-11-28",
        "2026-11-28T07:06:14+08:00",
        prev_window_end="2026-11-27T06:57:18+08:00",
    )
    assert w["origin"] == "chained_prev_end"
    assert w["inclusive_start"] is False
    assert w["start"] == "2026-11-27T06:57:18+08:00"
    assert w["end"] == "2026-11-28T07:06:14+08:00"

    # Event at 06:58:30 (in the 2m42s gap under old 07:00 rule) is included today!
    assert check_timestamp_in_window("2026-11-27T06:58:30+08:00", w, "gap_event") is None
    # Exact boundary prev_end (06:57:18) belonged to yesterday and is excluded today
    assert check_timestamp_in_window("2026-11-27T06:57:18+08:00", w, "prev_boundary") is not None
    # Exact end is included today
    assert check_timestamp_in_window("2026-11-28T07:06:14+08:00", w, "curr_end") is None


def test_default_0700_when_prev_missing_and_utc_conversion():
    w = compute_daily_window("2026-11-28", "2026-11-28T08:00:00+08:00", prev_window_end=None)
    assert w["origin"] == "default_0700"
    assert w["inclusive_start"] is True
    assert w["start"] == "2026-11-27T07:00:00+08:00"
    # UTC 2026-11-27T23:30:00Z == 2026-11-28T07:30:00+08:00 -> inside
    assert check_timestamp_in_window("2026-11-27T23:30:00Z", w, "utc_item") is None
    # UTC 2026-11-26T22:59:59Z == 2026-11-27T06:59:59+08:00 -> outside
    assert check_timestamp_in_window("2026-11-26T22:59:59Z", w, "old_utc") is not None


def test_date_only_boundary_rejection():
    w = compute_daily_window("2026-11-28", "2026-11-28T07:06:14+08:00", prev_window_end=None)
    err = check_timestamp_in_window("2026-11-27", w, "date_only_overlap")
    assert err is not None
    assert "overlaps window boundary" in err


def test_rolling_week_dates():
    days = rolling_week_dates("2026-11-28")
    assert days == [
        "2026-11-22",
        "2026-11-23",
        "2026-11-24",
        "2026-11-25",
        "2026-11-26",
        "2026-11-27",
        "2026-11-28",
    ]


def test_prev_end_not_before_now_raises():
    with pytest.raises(ValueError):
        compute_daily_window(
            "2026-11-28",
            "2026-11-28T07:00:00+08:00",
            prev_window_end="2026-11-28T07:05:00+08:00",
        )
