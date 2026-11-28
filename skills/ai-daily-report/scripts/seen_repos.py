#!/usr/bin/env python3
"""Advisory 30-day open-source repo cooldown ledger for infra_practice."""
from __future__ import annotations

from datetime import date
import json
from pathlib import Path
from typing import Any

from send_state import atomic_write_json, locked_ledger

COOLDOWN_DAYS = 30


def seen_repos_path(project_root: Path) -> Path:
    return project_root / "cache" / "seen_repos.json"


def load_seen_repos(project_root: Path) -> dict[str, Any]:
    path = seen_repos_path(project_root)
    if not path.exists():
        return {"version": "2.0", "repos": {}}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"version": "2.0", "repos": {}}
    if not isinstance(payload, dict) or not isinstance(payload.get("repos"), dict):
        return {"version": "2.0", "repos": {}}
    return payload


def _repo_slugs(report: dict[str, Any]) -> list[str]:
    items = report.get("infra_practice", {}).get("items", [])
    return [str(item["repo_slug"]) for item in items if isinstance(item.get("repo_slug"), str) and item["repo_slug"]]


def check_seen_repos(
    report: dict[str, Any],
    seen: dict[str, Any],
    *,
    today: str,
    cooldown_days: int = COOLDOWN_DAYS,
) -> list[str]:
    """Return advisory notices for repos recently featured (never blocks delivery)."""
    target = date.fromisoformat(today)
    warnings: list[str] = []
    repos = seen.get("repos", {})
    for slug in _repo_slugs(report):
        record = repos.get(slug)
        if not record:
            continue
        try:
            last_listed = date.fromisoformat(str(record.get("last_listed", "")))
        except ValueError:
            continue
        delta = (target - last_listed).days
        if 0 < delta <= cooldown_days:
            warnings.append(
                f"repo {slug} was featured {delta}d ago on {last_listed.isoformat()} (advisory cooldown {cooldown_days}d)"
            )
    return warnings


def record_seen_repos(report: dict[str, Any], project_root: Path, *, today: str) -> int:
    slugs = _repo_slugs(report)
    if not slugs:
        return 0
    path = seen_repos_path(project_root)
    with locked_ledger(path):
        seen = load_seen_repos(project_root)
        for slug in slugs:
            rec = seen["repos"].setdefault(slug, {"first_seen": today, "last_listed": today})
            existing_first = str(rec.get("first_seen") or today)
            existing_last = str(rec.get("last_listed") or today)
            rec["first_seen"] = min(existing_first, today)
            rec["last_listed"] = max(existing_last, today)
        atomic_write_json(path, seen)
    return len(slugs)
