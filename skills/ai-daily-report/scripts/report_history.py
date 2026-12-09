#!/usr/bin/env python3
"""Archived-report cross-day history index and non-blocking advisory checks.

Uses `reports/daily/YYYY-MM-DD.json` strictly earlier than `target_date` as the
single source of truth (replacing the former `cache/seen_repos.json` dual-write).
"""
from __future__ import annotations

from datetime import date, timedelta
import json
from pathlib import Path
import re
from typing import Any, Iterator
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

REPO_COOLDOWN_DAYS = 30
EVENT_DEDUP_DAYS = 14
INTERVIEW_DEDUP_DAYS = 21
PRODUCT_CHURN_DAYS = 7
PRODUCT_CHURN_THRESHOLD = 3

_TRACKING_PARAMS = {"fbclid", "gclid", "mc_cid", "mc_eid"}
_X_SHARE_PARAMS = {"s", "t"}
_TWITTER_HOSTS = {"twitter.com", "www.twitter.com", "mobile.twitter.com", "www.x.com", "mobile.x.com"}
_X_STATUS_RE = re.compile(r"^/([^/]+)/status/(\d+)(?:/.*)?$", re.I)

SECTION_LABELS = {
    "models.items": "模型",
    "agents.team_cloud": "团队/云Agent",
    "agents.super_agent": "SuperAgent",
    "agents.personal_agent": "个人Agent",
    "agents.coding_agent": "编程Agent",
    "infra_practice": "底座/工程",
    "policy_security": "合规/安全",
    "interviews": "访谈",
    "watchlist": "观察",
}


def canonicalize_url(url: str | None) -> str:
    """Normalize a URL for cross-day matching while preserving meaningful query params and fragments."""
    if not isinstance(url, str):
        return ""
    raw = url.strip()
    if not raw:
        return ""
    try:
        parsed = urlsplit(raw)
        port = parsed.port
    except ValueError:
        return raw
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").lower()
    if not scheme or not host:
        return raw
    if host in _TWITTER_HOSTS:
        host = "x.com"
    netloc = host
    if port is not None and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
        netloc = f"{host}:{port}"

    path = parsed.path or ""
    is_x_status = False
    if host == "x.com":
        status_match = _X_STATUS_RE.match(path)
        if status_match:
            is_x_status = True
            path = f"/{status_match.group(1).lower()}/status/{status_match.group(2)}"
    path = path.rstrip("/")

    kept_query = sorted(
        (
            (k, v)
            for k, v in parse_qsl(parsed.query, keep_blank_values=True)
            if not k.lower().startswith("utm_")
            and k.lower() not in _TRACKING_PARAMS
            and not (is_x_status and k.lower() in _X_SHARE_PARAMS)
        ),
        key=lambda pair: pair[0],
    )
    query = urlencode(kept_query, doseq=True)
    fragment = parsed.fragment or ""
    return urlunsplit((scheme, netloc, path, query, fragment))


def iter_daily_entries(report: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Yield normalized item records from a daily report payload across all sections."""
    if not isinstance(report, dict):
        return

    models = report.get("models")
    model_items = models.get("items") if isinstance(models, dict) else None
    if isinstance(model_items, list):
        for item in model_items:
            if not isinstance(item, dict):
                continue
            url = str(item.get("source_url") or "")
            yield {
                "section": "models.items",
                "is_watchlist": False,
                "horizon_days": EVENT_DEDUP_DAYS,
                "product": str(item.get("vendor") or "").strip(),
                "is_agent_track": False,
                "title": str(item.get("title") or "").strip(),
                "url": url,
                "canonical_url": canonicalize_url(url),
                "dedup_key": str(item.get("dedup_key") or "").strip(),
                "repo_slug": "",
            }

    agents = report.get("agents")
    tracks = agents.get("tracks") if isinstance(agents, dict) else None
    if isinstance(tracks, dict):
        for track_name, items in tracks.items():
            if not isinstance(items, list):
                continue
            for item in items:
                if not isinstance(item, dict):
                    continue
                url = str(item.get("source_url") or "")
                yield {
                    "section": f"agents.{track_name}",
                    "is_watchlist": False,
                    "horizon_days": EVENT_DEDUP_DAYS,
                    "product": str(item.get("product") or "").strip(),
                    "is_agent_track": True,
                    "title": str(item.get("title") or "").strip(),
                    "url": url,
                    "canonical_url": canonicalize_url(url),
                    "dedup_key": str(item.get("dedup_key") or "").strip(),
                    "repo_slug": "",
                }

    infra = report.get("infra_practice")
    infra_items = infra.get("items") if isinstance(infra, dict) else None
    if isinstance(infra_items, list):
        for item in infra_items:
            if not isinstance(item, dict):
                continue
            url = str(item.get("source_url") or "")
            yield {
                "section": "infra_practice",
                "is_watchlist": False,
                "horizon_days": EVENT_DEDUP_DAYS,
                "product": "",
                "is_agent_track": False,
                "title": str(item.get("title") or "").strip(),
                "url": url,
                "canonical_url": canonicalize_url(url),
                "dedup_key": str(item.get("dedup_key") or "").strip(),
                "repo_slug": str(item.get("repo_slug") or "").strip(),
            }

    signals = report.get("signals_takeaways")
    if isinstance(signals, dict):
        policy_items = signals.get("policy_security")
        for item in policy_items if isinstance(policy_items, list) else ():
            if not isinstance(item, dict):
                continue
            url = str(item.get("source_url") or "")
            yield {
                "section": "policy_security",
                "is_watchlist": False,
                "horizon_days": EVENT_DEDUP_DAYS,
                "product": "",
                "is_agent_track": False,
                "title": str(item.get("title") or "").strip(),
                "url": url,
                "canonical_url": canonicalize_url(url),
                "dedup_key": str(item.get("dedup_key") or "").strip(),
                "repo_slug": "",
            }
        interview_items = signals.get("interviews")
        for item in interview_items if isinstance(interview_items, list) else ():
            if not isinstance(item, dict):
                continue
            url = str(item.get("source_url") or "")
            yield {
                "section": "interviews",
                "is_watchlist": False,
                "horizon_days": INTERVIEW_DEDUP_DAYS,
                "product": str(item.get("person") or "").strip(),
                "is_agent_track": False,
                "title": str(item.get("title") or "").strip(),
                "url": url,
                "canonical_url": canonicalize_url(url),
                "dedup_key": str(item.get("dedup_key") or "").strip(),
                "repo_slug": "",
            }

    watchlist_items = report.get("watchlist")
    for item in watchlist_items if isinstance(watchlist_items, list) else ():
        if not isinstance(item, dict):
            continue
        url = str(item.get("source_url") or "")
        yield {
            "section": "watchlist",
            "is_watchlist": True,
            "horizon_days": EVENT_DEDUP_DAYS,
            "product": "",
            "is_agent_track": False,
            "title": str(item.get("title") or "").strip(),
            "url": url,
            "canonical_url": canonicalize_url(url),
            "dedup_key": "",
            "repo_slug": "",
        }


def load_recent_history(
    project_root: Path,
    target_date: str,
    *,
    max_lookback_days: int = REPO_COOLDOWN_DAYS,
) -> dict[str, Any]:
    """Load recent cross-day history strictly from archived `reports/daily/*.json` (< target_date)."""
    target = date.fromisoformat(target_date)
    daily_dir = project_root / "reports" / "daily"

    scanned_dates: list[str] = []
    missing_dates_7d: list[str] = []
    unreadable_dates: list[str] = []
    repos: dict[str, dict[str, Any]] = {}
    entries: list[dict[str, Any]] = []
    by_url: dict[str, list[dict[str, Any]]] = {}
    by_dedup_key: dict[str, list[dict[str, Any]]] = {}
    product_days_7d: dict[str, dict[str, Any]] = {}

    for offset in range(1, max_lookback_days + 1):
        day = (target - timedelta(days=offset)).isoformat()
        arch_path = daily_dir / f"{day}.json"
        if not arch_path.exists():
            if offset <= PRODUCT_CHURN_DAYS:
                missing_dates_7d.append(day)
            continue
        try:
            payload = json.loads(arch_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            unreadable_dates.append(day)
            if offset <= PRODUCT_CHURN_DAYS:
                missing_dates_7d.append(day)
            continue
        if not isinstance(payload, dict):
            unreadable_dates.append(day)
            if offset <= PRODUCT_CHURN_DAYS:
                missing_dates_7d.append(day)
            continue

        scanned_dates.append(day)
        seen_products_today: set[str] = set()
        for item in iter_daily_entries(payload):
            rec = {
                **item,
                "date": day,
                "days_ago": offset,
            }
            entries.append(rec)
            if rec["canonical_url"]:
                by_url.setdefault(rec["canonical_url"], []).append(rec)
            if rec["dedup_key"]:
                by_dedup_key.setdefault(rec["dedup_key"].lower(), []).append(rec)
            if rec["repo_slug"]:
                slug_key = rec["repo_slug"].lower()
                repo_rec = repos.setdefault(slug_key, {"slug": rec["repo_slug"], "dates": []})
                if day not in repo_rec["dates"]:
                    repo_rec["dates"].append(day)
            if rec["is_agent_track"] and rec["product"] and offset <= PRODUCT_CHURN_DAYS:
                prod_key = rec["product"].lower()
                prod_rec = product_days_7d.setdefault(
                    prod_key,
                    {"label": rec["product"], "dates": [], "latest_title": rec["title"]},
                )
                if prod_key not in seen_products_today:
                    prod_rec["dates"].append(day)
                    seen_products_today.add(prod_key)

    scanned_dates.sort()
    missing_dates_7d.sort()
    unreadable_dates.sort()
    for repo_rec in repos.values():
        repo_rec["dates"].sort()
    for prod_rec in product_days_7d.values():
        prod_rec["dates"].sort()

    return {
        "version": "2.0",
        "target_date": target_date,
        "max_lookback_days": max_lookback_days,
        "scanned_dates": scanned_dates,
        "missing_dates_7d": missing_dates_7d,
        "unreadable_dates": unreadable_dates,
        "repos": repos,
        "entries": entries,
        "by_url": by_url,
        "by_dedup_key": by_dedup_key,
        "agent_product_days_7d": product_days_7d,
    }


def repo_seen_within_cooldown(
    slug: str,
    history: dict[str, Any] | None,
    *,
    target_date: str | None = None,
    cooldown_days: int = REPO_COOLDOWN_DAYS,
) -> tuple[str, int] | None:
    """Return (most_recent_prior_date, delta_days) if repo_slug appeared within cooldown_days before target_date."""
    if not slug or not isinstance(history, dict):
        return None
    repos = history.get("repos")
    if not isinstance(repos, dict):
        return None
    rec = repos.get(slug.lower())
    if not isinstance(rec, dict):
        return None
    ref_day_str = target_date or str(history.get("target_date") or "")
    if not ref_day_str:
        return None
    try:
        ref_day = date.fromisoformat(ref_day_str)
    except ValueError:
        return None

    best_date: str | None = None
    best_delta: int | None = None
    for raw_day in rec.get("dates") or []:
        try:
            d = date.fromisoformat(str(raw_day))
        except ValueError:
            continue
        delta = (ref_day - d).days
        if 0 < delta <= cooldown_days and (best_delta is None or delta < best_delta):
            best_delta = delta
            best_date = d.isoformat()
    if best_date is not None and best_delta is not None:
        return best_date, best_delta
    return None


def match_recent_url(
    url: str,
    history: dict[str, Any] | None,
    *,
    max_days: int | None = None,
) -> dict[str, Any] | None:
    """Return the most recent archived entry matching canonical_url within its dedup horizon."""
    if not url or not isinstance(history, dict):
        return None
    by_url = history.get("by_url")
    if not isinstance(by_url, dict):
        return None
    canon = canonicalize_url(url)
    if not canon:
        return None
    for entry in by_url.get(canon) or []:
        days_ago = entry.get("days_ago")
        horizon = (
            max_days
            if max_days is not None
            else int(
                entry.get("horizon_days")
                or (INTERVIEW_DEDUP_DAYS if entry.get("section") == "interviews" else EVENT_DEDUP_DAYS)
            )
        )
        if isinstance(days_ago, int) and 0 < days_ago <= horizon:
            return entry
    return None


def check_report_advisories(
    report: dict[str, Any],
    history: dict[str, Any] | None,
    *,
    today: str,
    repo_cooldown_days: int = REPO_COOLDOWN_DAYS,
    product_churn_threshold: int = PRODUCT_CHURN_THRESHOLD,
) -> list[str]:
    """Return non-blocking cross-day advisory notices for a daily report draft."""
    if not isinstance(history, dict):
        return []
    warnings: list[str] = []
    by_url = history.get("by_url") if isinstance(history.get("by_url"), dict) else {}
    by_dedup_key = history.get("by_dedup_key") if isinstance(history.get("by_dedup_key"), dict) else {}
    product_days_7d = (
        history.get("agent_product_days_7d") if isinstance(history.get("agent_product_days_7d"), dict) else {}
    )
    warned_products: set[str] = set()

    for item in iter_daily_entries(report):
        section = item["section"]
        title = item["title"]
        horizon = int(item["horizon_days"])

        slug = item["repo_slug"]
        if slug:
            hit = repo_seen_within_cooldown(slug, history, target_date=today, cooldown_days=repo_cooldown_days)
            if hit is not None:
                prev_date, delta = hit
                warnings.append(
                    f"repo {slug} was featured {delta}d ago on {prev_date} (advisory cooldown {repo_cooldown_days}d)"
                )

        matched_reasons: list[str] = []
        matched_entry: dict[str, Any] | None = None
        canon = item["canonical_url"]
        if canon:
            for prev in by_url.get(canon) or []:
                if isinstance(prev.get("days_ago"), int) and 0 < prev["days_ago"] <= horizon:
                    matched_entry = prev
                    matched_reasons.append("URL")
                    break

        dkey = item["dedup_key"].lower()
        if dkey:
            for prev in by_dedup_key.get(dkey) or []:
                if isinstance(prev.get("days_ago"), int) and 0 < prev["days_ago"] <= horizon:
                    if matched_entry is None:
                        matched_entry = prev
                        matched_reasons.append("dedup_key")
                    elif prev.get("date") == matched_entry.get("date") and prev.get("title") == matched_entry.get("title"):
                        matched_reasons.append("dedup_key")
                    else:
                        prev_lbl = SECTION_LABELS.get(str(prev.get("section")), str(prev.get("section")))
                        warnings.append(
                            f"repeat dedup_key in {section}: {title!r} matches {prev['date']} [{prev_lbl}] "
                            f"{prev['title']!r} ({prev['days_ago']}d ago)"
                        )
                    break

        if matched_entry is not None:
            prev_lbl = SECTION_LABELS.get(str(matched_entry.get("section")), str(matched_entry.get("section")))
            reason_str = "+".join(matched_reasons)
            warnings.append(
                f"repeat {reason_str} in {section}: {title!r} matches {matched_entry['date']} [{prev_lbl}] "
                f"{matched_entry['title']!r} ({matched_entry['days_ago']}d ago)"
            )

        if item["is_agent_track"] and item["product"]:
            prod_key = item["product"].lower()
            if prod_key not in warned_products:
                prod_rec = product_days_7d.get(prod_key)
                if isinstance(prod_rec, dict):
                    dates = prod_rec.get("dates") or []
                    if len(dates) >= product_churn_threshold:
                        warned_products.add(prod_key)
                        warnings.append(
                            f"high-frequency product {prod_rec.get('label', item['product'])}: "
                            f"already featured on {len(dates)} distinct days in last {PRODUCT_CHURN_DAYS}d "
                            f"(latest {dates[-1]}); verify today's update is a distinct milestone rather than routine patch churn"
                        )

    return warnings
