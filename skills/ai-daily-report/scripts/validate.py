#!/usr/bin/env python3
"""Deterministic structural validation for AIReport v2.0.

Only checks deterministic invariants (schema, window bounds, URL format,
report-internal dedup_key uniqueness, and hard-data delta consistency).
Never adds gates on editorial judgment fields.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
import re
from typing import Any
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator

from time_window import SHANGHAI, check_timestamp_in_window, parse_aware_shanghai, rolling_week_dates

SCHEMAS_DIR = Path(__file__).resolve().parent.parent / "schemas"
DATE_ONLY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def load_schema(kind: str) -> dict[str, Any]:
    path = SCHEMAS_DIR / f"{kind}_v2.schema.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _is_valid_http_url(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    raw = value.strip()
    if not raw or any(ch.isspace() for ch in raw):
        return False
    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except ValueError:
        return False
    if port is not None and not (1 <= port <= 65535):
        return False
    return parsed.scheme in {"http", "https"} and bool(parsed.hostname)


def _check_urls(obj: Any, path: str, errors: list[str]) -> None:
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key in {"source_url", "ref_url", "url"} and value is not None:
                if not _is_valid_http_url(value):
                    errors.append(f"{path}.{key}: invalid HTTP(S) URL {value!r}")
            else:
                _check_urls(value, f"{path}.{key}", errors)
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            _check_urls(item, f"{path}[{idx}]", errors)


def _check_recent_bound(value: Any, window_end: datetime, max_age_days: int, label: str) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    try:
        if DATE_ONLY.fullmatch(raw):
            dt = datetime.fromisoformat(raw).replace(tzinfo=SHANGHAI)
        else:
            dt = parse_aware_shanghai(raw, label)
    except ValueError as exc:
        return f"{label}: invalid timestamp {raw!r} ({exc})"
    if dt > window_end:
        return f"{label}: timestamp {dt.isoformat()} is after window.end"
    if dt < window_end - timedelta(days=max_age_days):
        return f"{label}: timestamp {dt.isoformat()} is older than {max_age_days} days"
    return None


def _match_delta_record(entry: dict[str, Any], hard_data_deltas: list[dict[str, Any]]) -> bool:
    for candidate in hard_data_deltas:
        if candidate.get("status") != "changed":
            continue
        if (
            candidate.get("source") == entry.get("source")
            and candidate.get("model") == entry.get("subject")
            and candidate.get("metric") == entry.get("metric")
            and candidate.get("unit") == entry.get("unit")
            and candidate.get("prev_date") == entry.get("prev_date")
            and candidate.get("curr_date") == entry.get("curr_date")
            and candidate.get("old_value") == entry.get("old_value")
            and candidate.get("new_value") == entry.get("new_value")
            and candidate.get("delta") == entry.get("delta")
            and candidate.get("change_pct") == entry.get("change_pct")
        ):
            return True
    return False


def validate_daily(
    report: dict[str, Any],
    *,
    manifest: dict[str, Any] | None,
    hard_data_deltas: list[dict[str, Any]] | None,
) -> list[str]:
    schema = load_schema("daily")
    validator = Draft202012Validator(schema)
    schema_errors = [
        f"schema.{'.'.join(map(str, err.path))}: {err.message}"
        for err in sorted(validator.iter_errors(report), key=lambda e: list(e.path))
    ]
    if schema_errors:
        return schema_errors

    errors: list[str] = []
    if manifest is None:
        errors.append("manifest is required for daily validation")
        return errors

    if report["date"] != manifest.get("date"):
        errors.append(f"report.date {report['date']!r} != manifest.date {manifest.get('date')!r}")
    if report["window"] != manifest.get("window"):
        errors.append("report.window differs from locked manifest.window")

    window = report["window"]
    try:
        window_end = parse_aware_shanghai(window["end"], "window.end")
    except ValueError as exc:
        errors.append(str(exc))
        return errors

    _check_urls(report, "report", errors)

    dedup_keys: set[str] = set()

    def record_dedup(key: str, label: str) -> None:
        if key in dedup_keys:
            errors.append(f"{label}: duplicate dedup_key {key!r}")
        dedup_keys.add(key)

    for idx, item in enumerate(report["models"]["items"]):
        label = f"models.items[{idx}]"
        err = check_timestamp_in_window(item["published_at"], window, label)
        if err:
            errors.append(err)
        record_dedup(item["dedup_key"], label)

    for track_name, items in report["agents"]["tracks"].items():
        for idx, item in enumerate(items):
            label = f"agents.tracks.{track_name}[{idx}]"
            err = check_timestamp_in_window(item["published_at"], window, label)
            if err:
                errors.append(err)
            record_dedup(item["dedup_key"], label)

    for idx, item in enumerate(report["infra_practice"]["items"]):
        label = f"infra_practice.items[{idx}]"
        err = _check_recent_bound(item.get("published_at"), window_end, 14, label)
        if err:
            errors.append(err)
        record_dedup(item["dedup_key"], label)

    for idx, item in enumerate(report["signals_takeaways"]["policy_security"]):
        label = f"signals_takeaways.policy_security[{idx}]"
        err = check_timestamp_in_window(item["published_at"], window, label)
        if err:
            errors.append(err)
        record_dedup(item["dedup_key"], label)

    for idx, item in enumerate(report["signals_takeaways"]["interviews"]):
        label = f"signals_takeaways.interviews[{idx}]"
        err = _check_recent_bound(item["published_at"], window_end, 21, label)
        if err:
            errors.append(err)
        record_dedup(item["dedup_key"], label)

    deltas_pool = hard_data_deltas if hard_data_deltas is not None else []
    for idx, entry in enumerate(report["models"]["market_deltas"]):
        if entry["kind"] == "delta" and not _match_delta_record(entry, deltas_pool):
            errors.append(
                f"models.market_deltas[{idx}]: delta for {entry['source']}/{entry['subject']}/{entry['metric']} "
                "does not match computed hard_data_delta record"
            )

    return errors


def validate_weekly(
    report: dict[str, Any],
    *,
    manifest: dict[str, Any] | None,
) -> list[str]:
    schema = load_schema("weekly")
    validator = Draft202012Validator(schema)
    schema_errors = [
        f"schema.{'.'.join(map(str, err.path))}: {err.message}"
        for err in sorted(validator.iter_errors(report), key=lambda e: list(e.path))
    ]
    if schema_errors:
        return schema_errors

    errors: list[str] = []
    if manifest is None:
        errors.append("manifest is required for weekly validation")
        return errors

    if report["week_start"] != manifest.get("week_start") or report["week_end"] != manifest.get("week_end"):
        errors.append("report week_start/week_end differs from locked weekly manifest")

    expected_days = rolling_week_dates(report["week_end"])
    if report["week_start"] != expected_days[0]:
        errors.append(f"week_start {report['week_start']!r} != rolling week start {expected_days[0]!r}")

    manifest_days = manifest.get("days")
    if not isinstance(manifest_days, list) or [d.get("date") for d in manifest_days if isinstance(d, dict)] != expected_days:
        errors.append("weekly manifest.days missing or does not cover rolling week")
    else:
        allowed_kinds = {"json", "md_fallback", "missing"}
        bad_kinds = [d.get("kind") for d in manifest_days if d.get("kind") not in allowed_kinds]
        if bad_kinds:
            errors.append(f"weekly manifest.days contains unsupported kinds: {bad_kinds!r}")
        expected_by_bucket = {
            "used": sorted(d["date"] for d in manifest_days if d.get("kind") == "json"),
            "fallback_md": sorted(d["date"] for d in manifest_days if d.get("kind") == "md_fallback"),
            "missing": sorted(d["date"] for d in manifest_days if d.get("kind") == "missing"),
        }
        for bucket, expected_list in expected_by_bucket.items():
            actual_list = report["source_days"][bucket]
            if len(actual_list) != len(set(actual_list)):
                errors.append(f"source_days.{bucket}: contains duplicate dates")
            elif sorted(actual_list) != expected_list:
                errors.append(
                    f"source_days.{bucket} {sorted(actual_list)!r} != manifest {expected_list!r}"
                )

    _check_urls(report, "report", errors)

    week_start = report["week_start"]
    week_end = report["week_end"]
    for idx, item in enumerate(report["models_update"]):
        for sidx, src in enumerate(item["sources"]):
            if not (week_start <= src["date"] <= week_end):
                errors.append(f"models_update[{idx}].sources[{sidx}]: date {src['date']} outside week [{week_start}, {week_end}]")

    for track_name, track in report["agent_tracks"].items():
        for idx, upd in enumerate(track["updates"]):
            if not (week_start <= upd["date"] <= week_end):
                errors.append(f"agent_tracks.{track_name}.updates[{idx}]: date {upd['date']} outside week")

    for idx, risk in enumerate(report["next_week_focus"]["risks"]):
        if not (week_start <= risk["date"] <= week_end):
            errors.append(f"next_week_focus.risks[{idx}]: date {risk['date']} outside week")

    return errors
