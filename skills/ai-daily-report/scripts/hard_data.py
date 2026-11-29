#!/usr/bin/env python3
"""Deterministic hard-data snapshot & cross-day delta helpers."""
from __future__ import annotations

from datetime import date, timedelta
import json
from pathlib import Path
from typing import Any

from time_window import parse_aware_shanghai

SNAPSHOT_FILENAME = "hard_data_snapshot.json"
DEFAULT_LOOKBACK_DAYS = 7
NUMERIC_FIELDS = (
    "elo",
    "rank",
    "index_score",
    "input_price_per_mtok",
    "output_price_per_mtok",
    "cache_read_price_per_mtok",
    "cache_write_price_per_mtok",
)
DEFAULT_UNITS = {
    "elo": "Elo",
    "rank": "rank",
    "index_score": "分",
    "input_price_per_mtok": "USD/Mtok",
    "output_price_per_mtok": "USD/Mtok",
    "cache_read_price_per_mtok": "USD/Mtok",
    "cache_write_price_per_mtok": "USD/Mtok",
}


def snapshot_path(project_root: Path, day: str) -> Path:
    return project_root / "cache" / day / SNAPSHOT_FILENAME


def load_snapshot(project_root: Path, day: str) -> dict[str, Any] | None:
    path = snapshot_path(project_root, day)
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or payload.get("date") != day or not isinstance(payload.get("sources"), dict):
        return None
    for src_payload in payload["sources"].values():
        if not isinstance(src_payload, dict):
            return None
        observed = src_payload.get("observed_at")
        if not isinstance(observed, str) or not observed.strip():
            return None
        try:
            obs_dt = parse_aware_shanghai(observed, "snapshot.observed_at")
        except ValueError:
            return None
        if obs_dt.date().isoformat() != day:
            return None
    return payload


def find_previous_snapshot(
    project_root: Path, day: str, lookback_days: int = DEFAULT_LOOKBACK_DAYS
) -> tuple[str, dict[str, Any]] | None:
    target = date.fromisoformat(day)
    for offset in range(1, lookback_days + 1):
        prev_day = (target - timedelta(days=offset)).isoformat()
        payload = load_snapshot(project_root, prev_day)
        if payload is not None:
            return prev_day, payload
    return None


def _model_index(source_payload: dict[str, Any] | None) -> dict[str, dict[str, Any]]:
    if not source_payload:
        return {}
    return {
        str(entry.get("model", "")): entry
        for entry in source_payload.get("models", [])
        if entry.get("model")
    }


def _resolve_unit(source_payload: dict[str, Any] | None, entry: dict[str, Any] | None, field: str) -> str:
    if entry and isinstance(entry.get("unit"), str) and entry["unit"].strip():
        return entry["unit"].strip()
    if entry and isinstance(entry.get("units"), dict) and isinstance(entry["units"].get(field), str):
        return entry["units"][field].strip()
    if source_payload and isinstance(source_payload.get("unit"), str) and source_payload["unit"].strip():
        return source_payload["unit"].strip()
    return DEFAULT_UNITS.get(field, "")


def compute_hard_data_delta(
    prev: dict[str, Any] | None,
    curr: dict[str, Any],
    *,
    prev_date: str | None,
    curr_date: str,
) -> list[dict[str, Any]]:
    """Compute deterministic deltas with explicit baseline, unit, and pricing-basis guards."""
    deltas: list[dict[str, Any]] = []
    prev_sources = (prev or {}).get("sources") or {}
    for source_name, curr_payload in (curr.get("sources") or {}).items():
        prev_payload = prev_sources.get(source_name)
        prev_models = _model_index(prev_payload)
        for model, entry in _model_index(curr_payload).items():
            baseline = prev_models.get(model)
            curr_basis = entry.get("pricing_basis")
            prev_basis = baseline.get("pricing_basis") if baseline else None
            for field in NUMERIC_FIELDS:
                if field not in entry:
                    continue
                new_value = entry[field]
                if not isinstance(new_value, (int, float)) or isinstance(new_value, bool):
                    continue
                curr_unit = _resolve_unit(curr_payload, entry, field)
                old_value = baseline.get(field) if baseline else None
                if old_value is None or prev_date is None:
                    deltas.append(
                        {
                            "source": source_name,
                            "model": model,
                            "metric": field,
                            "unit": curr_unit,
                            "prev_date": None,
                            "curr_date": curr_date,
                            "old_value": None,
                            "new_value": new_value,
                            "delta": None,
                            "change_pct": None,
                            "status": "new_entry",
                        }
                    )
                    continue
                prev_unit = _resolve_unit(prev_payload, baseline, field)
                if prev_unit != curr_unit:
                    deltas.append(
                        {
                            "source": source_name,
                            "model": model,
                            "metric": field,
                            "unit": curr_unit,
                            "prev_unit": prev_unit,
                            "prev_date": prev_date,
                            "curr_date": curr_date,
                            "old_value": old_value,
                            "new_value": new_value,
                            "delta": None,
                            "change_pct": None,
                            "status": "unit_mismatch",
                        }
                    )
                    continue
                if curr_basis != prev_basis:
                    deltas.append(
                        {
                            "source": source_name,
                            "model": model,
                            "metric": field,
                            "unit": curr_unit,
                            "prev_basis": prev_basis,
                            "curr_basis": curr_basis,
                            "prev_date": prev_date,
                            "curr_date": curr_date,
                            "old_value": old_value,
                            "new_value": new_value,
                            "delta": None,
                            "change_pct": None,
                            "status": "basis_changed",
                        }
                    )
                    continue
                if isinstance(old_value, (int, float)) and not isinstance(old_value, bool) and old_value != new_value:
                    diff = round(new_value - old_value, 6)
                    pct = round(((new_value - old_value) / old_value) * 100, 2) if old_value != 0 else None
                    deltas.append(
                        {
                            "source": source_name,
                            "model": model,
                            "metric": field,
                            "unit": curr_unit,
                            "prev_date": prev_date,
                            "curr_date": curr_date,
                            "old_value": old_value,
                            "new_value": new_value,
                            "delta": diff,
                            "change_pct": pct,
                            "status": "changed",
                        }
                    )
    return deltas
