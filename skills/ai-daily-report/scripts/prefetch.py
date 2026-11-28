#!/usr/bin/env python3
"""Concurrent deterministic pre-fetcher for AIReport v2.0."""
from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
import html as html_lib
import os
from pathlib import Path
import re
import threading
from typing import Any
from urllib.parse import urljoin, urlparse
import xml.etree.ElementTree as ET

from bs4 import BeautifulSoup
import requests

from time_window import SHANGHAI, parse_aware_shanghai

DEFAULT_TIMEOUT = 15
USER_AGENT = "AIReport/2.0 (+https://github.com/codex/aireport)"
MAX_WORKERS = 8
MAX_DIGEST_ITEMS = {
    "hn_api": 50,
    "aihot_api": 60,
}
DEFAULT_MAX_ITEMS = 20

SHELL_MARKERS = (
    "<title>just a moment",
    "cf-error-details",
    "please enable javascript",
    "enable javascript and cookies",
    "access denied",
)


class DomainLimiter:
    """Limit concurrent requests per target host to avoid 429 bursts."""

    def __init__(self, per_host: int = 2) -> None:
        self._per_host = per_host
        self._lock = threading.Lock()
        self._sems: dict[str, threading.Semaphore] = {}

    def semaphore(self, url: str) -> threading.Semaphore:
        host = urlparse(url).netloc.lower() or "default"
        with self._lock:
            sem = self._sems.get(host)
            if sem is None:
                sem = threading.Semaphore(self._per_host)
                self._sems[host] = sem
            return sem


def _clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", html_lib.unescape(text or "")).strip()


def _parse_any_dt(raw: str | None) -> str | None:
    if not raw or not isinstance(raw, str):
        return None
    val = raw.strip()
    if not val or re.fullmatch(r"\d{4}-\d{2}-\d{2}", val):
        return None
    try:
        dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=SHANGHAI)
        return dt.astimezone(SHANGHAI).isoformat()
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(val)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=SHANGHAI)
        return dt.astimezone(SHANGHAI).isoformat()
    except (TypeError, ValueError):
        return None


def _http_get(
    session: requests.Session,
    limiter: DomainLimiter,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: int = DEFAULT_TIMEOUT,
) -> requests.Response:
    req_headers = {"User-Agent": USER_AGENT, **(headers or {})}
    with limiter.semaphore(url):
        return session.get(url, headers=req_headers, timeout=timeout)


def _first_xml_child(node: ET.Element, paths: tuple[str, ...], ns: dict[str, str] | None = None) -> ET.Element | None:
    for path in paths:
        child = node.find(path, ns) if ns is not None and ":" in path else node.find(path)
        if child is not None:
            return child
    return None


def _first_xml_text(node: ET.Element, paths: tuple[str, ...], ns: dict[str, str] | None = None) -> str:
    for path in paths:
        val = node.findtext(path, namespaces=ns) if ns is not None and ":" in path else node.findtext(path)
        if val is not None and val.strip():
            return val
    return ""


def _fetch_rss(source: dict[str, Any], session: requests.Session, limiter: DomainLimiter) -> dict[str, Any]:
    url = source["url"]
    resp = _http_get(session, limiter, url)
    if resp.status_code != 200:
        return {"status": "error", "error": f"HTTP {resp.status_code}", "items": []}
    try:
        root = ET.fromstring(resp.content)
    except ET.ParseError as exc:
        return {"status": "error", "error": f"XML parse error: {exc}", "items": []}

    items: list[dict[str, Any]] = []
    # RSS 2.0
    channel_items = root.findall("./channel/item")
    if channel_items:
        for node in channel_items:
            title = _clean_text(node.findtext("title") or "")
            link = _clean_text(node.findtext("link") or "")
            pub = _parse_any_dt(_first_xml_text(node, ("pubDate", "{http://purl.org/dc/elements/1.1/}date")))
            desc = _clean_text(BeautifulSoup(node.findtext("description") or "", "html.parser").get_text())
            if title and link:
                items.append({"title": title, "url": link, "published_at": pub, "precision": "exact" if pub else "unknown", "snippet": desc[:220]})
    else:
        # Atom
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        entries = root.findall("atom:entry", ns)
        if not entries:
            entries = root.findall("entry")
        for node in entries:
            title = _clean_text(_first_xml_text(node, ("atom:title", "title"), ns))
            link_el = _first_xml_child(node, ("atom:link[@rel='alternate']", "atom:link", "link"), ns)
            link = (link_el.attrib.get("href") or _clean_text(link_el.text or "")).strip() if link_el is not None else ""
            pub = _parse_any_dt(_first_xml_text(node, ("atom:published", "atom:updated", "published", "updated"), ns))
            summ = _clean_text(
                BeautifulSoup(_first_xml_text(node, ("atom:summary", "atom:content", "summary", "content"), ns), "html.parser").get_text()
            )
            if title and link:
                items.append({"title": title, "url": link, "published_at": pub, "precision": "exact" if pub else "unknown", "snippet": summ[:220]})
    return {"status": "ok", "items": items}


_HTML_DATE_RE = re.compile(
    r"(\d{4}-\d{2}-\d{2}|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},?\s+\d{4}|\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日)",
    re.I,
)
_BOILERPLATE_TITLES = {
    "all posts",
    "back to blog",
    "contact sales",
    "contact contact sales",
    "copy rss feed url",
    "documentation index",
    "download",
    "features",
    "filters",
    "get started",
    "learn more",
    "navigation menu",
    "read more",
    "see what's new",
    "sign in",
    "try for free",
}


def _extract_html_date(node: Any, fallback_text: str) -> tuple[str | None, str]:
    time_tag = node.find("time") if hasattr(node, "find") else None
    if time_tag is not None:
        raw_attr = (time_tag.get("datetime") or _clean_text(time_tag.get_text(" "))).strip()
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_attr):
            return raw_attr, "date_hint"
        dt_attr = _parse_any_dt(raw_attr)
        if dt_attr:
            return dt_attr, "exact"
    match = _HTML_DATE_RE.search(fallback_text)
    if match:
        return match.group(1), "date_hint"
    return None, "unknown"


def _is_usable_html_link(base_url: str, href: str, title: str) -> str | None:
    if not href or href.startswith(("#", "javascript:", "mailto:")):
        return None
    clean_title = title.strip()
    lower_title = clean_title.lower()
    if len(clean_title) < 8 or lower_title in _BOILERPLATE_TITLES:
        return None
    if lower_title.startswith(("follow @", "filters (", "/llms.txt")):
        return None
    full_url = urljoin(base_url, href.strip())
    base_parsed = urlparse(base_url)
    target_parsed = urlparse(full_url)
    if target_parsed.netloc == base_parsed.netloc and target_parsed.path.rstrip("/") == base_parsed.path.rstrip("/"):
        # Skip anchor-only jumps and filter-only self links on the index page
        if target_parsed.fragment or not target_parsed.query or "spoken_language_code=" in target_parsed.query:
            return None
    if target_parsed.fragment and target_parsed.path == base_parsed.path:
        return None
    return full_url.split("#", 1)[0]


def _fetch_html(source: dict[str, Any], session: requests.Session, limiter: DomainLimiter) -> dict[str, Any]:
    url = source["url"]
    resp = _http_get(session, limiter, url)
    if resp.status_code != 200:
        return {"status": "error", "error": f"HTTP {resp.status_code}", "items": []}
    raw = resp.text or ""
    lower = raw.lower()
    if any(marker in lower for marker in SHELL_MARKERS):
        return {"status": "shell_needs_search", "error": "Cloudflare or JS shell detected", "items": []}

    soup = BeautifulSoup(raw, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "nav", "footer", "aside", "select", "details"]):
        tag.decompose()
    for tag in soup.select('[role="navigation"], [role="menu"]'):
        tag.decompose()
    text = _clean_text(soup.get_text(" "))
    if len(text) < 200:
        return {"status": "shell_needs_search", "error": "Empty or minimal rendered HTML", "items": []}

    items: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    visited_ids: set[int] = set()

    # 1. Semantic <article> cards first so nested headings/links stay consolidated and scoped.
    for article in soup.find_all("article"):
        if len(items) >= 35:
            break
        for desc in article.descendants:
            if hasattr(desc, "name"):
                visited_ids.add(id(desc))
        links = [
            a for a in article.find_all("a", href=True)
            if _is_usable_html_link(url, a.get("href", ""), _clean_text(a.get_text(" ")))
        ]
        if not links:
            continue
        heading = article.find(["h1", "h2", "h3"])
        primary_a = heading.find("a", href=True) if heading else None
        if primary_a is None or not _is_usable_html_link(url, primary_a.get("href", ""), _clean_text(primary_a.get_text(" "))):
            primary_a = max(links, key=lambda a: len(_clean_text(a.get_text(" "))))
        title = _clean_text((heading or primary_a).get_text(" "))
        full_url = _is_usable_html_link(url, primary_a.get("href", ""), title)
        if not full_url or full_url in seen_urls:
            continue
        article_text = _clean_text(article.get_text(" "))
        pub, precision = _extract_html_date(article, article_text)
        seen_urls.add(full_url)
        items.append({
            "title": title[:120],
            "url": full_url,
            "published_at": pub,
            "precision": precision,
            "snippet": article_text[:220],
        })

    # 2. Remaining standalone headings or tightly scoped links outside <article>.
    for block in soup.find_all(["h2", "h3", "a"]):
        if len(items) >= 35:
            break
        if id(block) in visited_ids:
            continue
        if block.name in {"h2", "h3"}:
            a = block.find("a", href=True)
            if not a:
                continue
            for desc in block.descendants:
                if hasattr(desc, "name"):
                    visited_ids.add(id(desc))
            title = _clean_text(block.get_text(" "))
            full_url = _is_usable_html_link(url, a.get("href", ""), title)
            if not full_url or full_url in seen_urls:
                continue
            pub, precision = _extract_html_date(block, title)
            seen_urls.add(full_url)
            items.append({
                "title": title[:120],
                "url": full_url,
                "published_at": pub,
                "precision": precision,
                "snippet": title[:220],
            })
        elif block.name == "a" and block.get("href"):
            title = _clean_text(block.get_text(" "))
            full_url = _is_usable_html_link(url, block.get("href", ""), title)
            if not full_url or full_url in seen_urls:
                continue
            row = block.find_parent(["li", "tr"])
            scope = row if row is not None else (
                block.parent if block.parent is not None and len(block.parent.find_all("a", href=True)) <= 2 else block
            )
            scope_text = _clean_text(scope.get_text(" "))
            pub, precision = _extract_html_date(scope, scope_text)
            seen_urls.add(full_url)
            items.append({
                "title": title[:120],
                "url": full_url,
                "published_at": pub,
                "precision": precision,
                "snippet": scope_text[:220],
            })

    if not items:
        return {"status": "shell_needs_search", "error": "No extractable entries found in HTML", "items": [{"title": source["name"], "url": url, "published_at": None, "precision": "unknown", "snippet": text[:240]}]}
    return {"status": "ok", "items": items}


def _github_headers() -> dict[str, str]:
    headers = {"Accept": "application/vnd.github+json"}
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _fetch_github_releases(source: dict[str, Any], session: requests.Session, limiter: DomainLimiter) -> dict[str, Any]:
    repo = source["repo"]
    url = f"https://api.github.com/repos/{repo}/releases?per_page=8"
    resp = _http_get(session, limiter, url, headers=_github_headers())
    if resp.status_code in {403, 429}:
        return {"status": "rate_limited", "error": f"GitHub API HTTP {resp.status_code}", "items": []}
    if resp.status_code != 200:
        return {"status": "error", "error": f"GitHub API HTTP {resp.status_code}", "items": []}
    try:
        data = resp.json()
    except ValueError:
        return {"status": "error", "error": "GitHub API invalid JSON", "items": []}
    if not isinstance(data, list):
        return {"status": "error", "error": "GitHub API malformed payload", "items": []}
    items = []
    for rel in data:
        if not isinstance(rel, dict):
            continue
        pub = _parse_any_dt(rel.get("published_at") or rel.get("created_at"))
        tag = rel.get("tag_name") or ""
        name = rel.get("name") or tag
        body = _clean_text(rel.get("body") or "")
        items.append({
            "title": f"{repo} {name}".strip(),
            "url": rel.get("html_url") or f"https://github.com/{repo}/releases",
            "published_at": pub,
            "precision": "exact" if pub else "unknown",
            "snippet": body[:220],
        })
    return {"status": "ok", "items": items}


def _fetch_github_org(source: dict[str, Any], session: requests.Session, limiter: DomainLimiter) -> dict[str, Any]:
    org = source["org"]
    url = f"https://api.github.com/orgs/{org}/repos?sort=updated&direction=desc&per_page=8"
    resp = _http_get(session, limiter, url, headers=_github_headers())
    if resp.status_code in {403, 429}:
        return {"status": "rate_limited", "error": f"GitHub API HTTP {resp.status_code}", "items": []}
    if resp.status_code != 200:
        return {"status": "error", "error": f"GitHub API HTTP {resp.status_code}", "items": []}
    try:
        data = resp.json()
    except ValueError:
        return {"status": "error", "error": "GitHub org invalid JSON", "items": []}
    if not isinstance(data, list):
        return {"status": "error", "error": "GitHub org malformed payload", "items": []}
    items = []
    for repo in data:
        if not isinstance(repo, dict):
            continue
        pub = _parse_any_dt(repo.get("pushed_at") or repo.get("updated_at"))
        items.append({
            "title": repo.get("full_name", ""),
            "url": repo.get("html_url", ""),
            "published_at": pub,
            "precision": "exact" if pub else "unknown",
            "snippet": _clean_text(repo.get("description") or "")[:220],
        })
    return {"status": "ok", "items": items}


def _fetch_hf_org(source: dict[str, Any], session: requests.Session, limiter: DomainLimiter) -> dict[str, Any]:
    org = source["org"]
    url = f"https://huggingface.co/api/models?author={org}&sort=createdAt&direction=-1&limit=8"
    resp = _http_get(session, limiter, url)
    if resp.status_code != 200:
        return {"status": "error", "error": f"HF API HTTP {resp.status_code}", "items": []}
    try:
        data = resp.json()
    except ValueError:
        return {"status": "error", "error": "HF API invalid JSON", "items": []}
    if not isinstance(data, list):
        return {"status": "error", "error": "HF API malformed payload", "items": []}
    items = []
    for model in data:
        if not isinstance(model, dict):
            continue
        mid = model.get("id") or model.get("modelId") or ""
        pub = _parse_any_dt(model.get("createdAt") or model.get("lastModified"))
        tags = ", ".join(model.get("tags", [])[:5]) if isinstance(model.get("tags"), list) else ""
        items.append({
            "title": mid,
            "url": f"https://huggingface.co/{mid}",
            "published_at": pub,
            "precision": "exact" if pub else "unknown",
            "snippet": f"pipeline={model.get('pipeline_tag', '')} tags={tags}"[:220],
        })
    return {"status": "ok", "items": items}


def _fetch_aihot(source: dict[str, Any], window: dict[str, Any], session: requests.Session, limiter: DomainLimiter) -> dict[str, Any]:
    base_url = source["url"]
    win_start = parse_aware_shanghai(window["start"], "window.start")
    win_end = parse_aware_shanghai(window["end"], "window.end")
    inclusive = bool(window.get("inclusive_start", True))

    cursor: str | None = None
    seen_cursors: set[str] = set()
    items: list[dict[str, Any]] = []
    pages = 0
    status = "ok"
    error_msg = ""

    while pages < 12:
        page_url = base_url if cursor is None else f"{base_url}&cursor={requests.utils.quote(cursor, safe='')}"
        try:
            resp = _http_get(session, limiter, page_url)
        except requests.RequestException as exc:
            status = "partial" if pages > 0 else "error"
            error_msg = f"AI HOT request failed on page {pages + 1}: {exc}"
            break
        if resp.status_code != 200:
            status = "partial" if pages > 0 else "error"
            error_msg = f"AI HOT HTTP {resp.status_code} on page {pages + 1}"
            break
        if "json" not in (resp.headers.get("Content-Type") or "").lower():
            status = "partial" if pages > 0 else "error"
            error_msg = f"AI HOT non-JSON response on page {pages + 1}"
            break
        try:
            body = resp.json()
        except ValueError:
            status = "partial" if pages > 0 else "error"
            error_msg = f"AI HOT invalid JSON on page {pages + 1}"
            break
        if not isinstance(body, dict) or not isinstance(body.get("items"), list):
            status = "partial" if pages > 0 else "error"
            error_msg = f"AI HOT malformed payload on page {pages + 1}"
            break
        raw_items = body["items"]
        pages += 1

        earliest_sort_dt: datetime | None = None
        for row in raw_items:
            if not isinstance(row, dict):
                continue
            pub_raw = row.get("publishedAt")
            disc_raw = row.get("discoveredAt")
            sort_iso = _parse_any_dt(pub_raw or disc_raw)
            precision = "exact" if pub_raw else "inferred"
            if sort_iso:
                dt = parse_aware_shanghai(sort_iso, "aihot_sort")
                if earliest_sort_dt is None or dt < earliest_sort_dt:
                    earliest_sort_dt = dt
                in_start = (dt >= win_start) if inclusive else (dt > win_start)
                if not in_start or dt > win_end:
                    continue
            links = row.get("links") if isinstance(row.get("links"), dict) else {}
            orig = links.get("original") or row.get("url") or ""
            items.append({
                "title": _clean_text(row.get("title") or ""),
                "url": orig,
                "published_at": sort_iso,
                "precision": precision,
                "snippet": _clean_text(row.get("summary") or row.get("sourceName") or "")[:220],
            })

        page_info = body.get("page") if isinstance(body.get("page"), dict) else {}
        has_more = bool(page_info.get("hasMore"))
        next_cursor = page_info.get("nextCursor")
        if earliest_sort_dt is not None and earliest_sort_dt < win_start:
            break
        if not has_more:
            break
        if not next_cursor or not isinstance(next_cursor, str):
            status = "partial"
            error_msg = "AI HOT reported hasMore=true without valid nextCursor"
            break
        if next_cursor in seen_cursors:
            status = "partial"
            error_msg = "AI HOT duplicate cursor detected"
            break
        seen_cursors.add(next_cursor)
        cursor = next_cursor
    else:
        status = "partial"
        error_msg = "AI HOT reached page budget (12)"

    result: dict[str, Any] = {"status": status, "pages": pages, "items": items}
    if error_msg:
        result["error"] = error_msg
    return result


def _fetch_hn(source: dict[str, Any], session: requests.Session, limiter: DomainLimiter) -> dict[str, Any]:
    resp = _http_get(session, limiter, source["url"])
    if resp.status_code != 200:
        return {"status": "error", "error": f"HN HTTP {resp.status_code}", "items": []}
    try:
        story_raw = resp.json()
    except ValueError:
        return {"status": "error", "error": "HN invalid JSON", "items": []}
    if not isinstance(story_raw, list):
        return {"status": "error", "error": "HN malformed story list", "items": []}
    story_ids = story_raw[:50]

    def load_story(sid: int) -> dict[str, Any] | None:
        try:
            r = _http_get(session, limiter, f"https://hacker-news.firebaseio.com/v0/item/{sid}.json", timeout=8)
            if r.status_code != 200:
                return None
            obj = r.json()
            if not isinstance(obj, dict) or not obj.get("title"):
                return None
            ts = obj.get("time")
            pub = None
            if isinstance(ts, (int, float)) and not isinstance(ts, bool):
                try:
                    pub = datetime.fromtimestamp(ts, tz=SHANGHAI).isoformat()
                except (OverflowError, OSError, ValueError):
                    pub = None
            return {
                "title": _clean_text(obj["title"]),
                "url": obj.get("url") or f"https://news.ycombinator.com/item?id={sid}",
                "published_at": pub,
                "precision": "exact" if pub else "unknown",
                "snippet": f"score={obj.get('score', 0)} comments={obj.get('descendants', 0)} hn=https://news.ycombinator.com/item?id={sid}",
            }
        except (requests.RequestException, ValueError, TypeError, OverflowError, OSError):
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = [item for item in pool.map(load_story, story_ids) if item is not None]
    if story_ids and not results:
        return {"status": "error", "error": f"all {len(story_ids)} HN item requests failed", "items": []}
    if story_ids and len(results) < (len(story_ids) + 1) // 2:
        return {"status": "partial", "error": f"only {len(results)}/{len(story_ids)} HN items loaded", "items": results}
    return {"status": "ok", "items": results}


def _fetch_openrouter(source: dict[str, Any], session: requests.Session, limiter: DomainLimiter) -> dict[str, Any]:
    resp = _http_get(session, limiter, source["url"])
    if resp.status_code != 200:
        return {"status": "error", "error": f"OpenRouter HTTP {resp.status_code}", "items": [], "snapshot_models": []}
    try:
        body = resp.json()
    except ValueError:
        return {"status": "error", "error": "OpenRouter invalid JSON", "items": [], "snapshot_models": []}
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, list):
        return {"status": "error", "error": "OpenRouter malformed payload", "items": [], "snapshot_models": []}
    models = []
    for row in data:
        if not isinstance(row, dict):
            continue
        pricing = row.get("pricing") or {}
        if not isinstance(pricing, dict):
            continue
        try:
            inp = round(float(pricing["prompt"]) * 1_000_000, 6)
            out = round(float(pricing["completion"]) * 1_000_000, 6)
        except (KeyError, TypeError, ValueError):
            continue
        model_id = str(row.get("id") or "").strip()
        if model_id and inp >= 0 and out >= 0:
            models.append({
                "model": model_id,
                "input_price_per_mtok": inp,
                "output_price_per_mtok": out,
                "unit": "USD/Mtok",
            })
    if not models:
        return {"status": "error", "error": "OpenRouter returned 0 pricing models", "items": [], "snapshot_models": []}
    return {
        "status": "ok",
        "items": [{"title": f"OpenRouter loaded {len(models)} model pricing rows", "url": "https://openrouter.ai/models", "published_at": datetime.now(SHANGHAI).isoformat(), "precision": "exact", "snippet": "Snapshot saved to hard_data_snapshot.json"}],
        "snapshot_models": models,
        "observed_at": datetime.now(SHANGHAI).isoformat(),
    }


def _fetch_one(source: dict[str, Any], group: str, window: dict[str, Any], session: requests.Session, limiter: DomainLimiter) -> dict[str, Any]:
    adapter = source["adapter"]
    if adapter == "search_only":
        res = {"status": "search_only", "items": []}
    else:
        try:
            if adapter == "rss":
                res = _fetch_rss(source, session, limiter)
            elif adapter == "html":
                res = _fetch_html(source, session, limiter)
            elif adapter == "github_releases":
                res = _fetch_github_releases(source, session, limiter)
            elif adapter == "github_org":
                res = _fetch_github_org(source, session, limiter)
            elif adapter == "hf_org":
                res = _fetch_hf_org(source, session, limiter)
            elif adapter == "aihot_api":
                res = _fetch_aihot(source, window, session, limiter)
            elif adapter == "hn_api":
                res = _fetch_hn(source, session, limiter)
            elif adapter == "openrouter_api":
                res = _fetch_openrouter(source, session, limiter)
            else:
                res = {"status": "error", "error": f"Unknown adapter {adapter}", "items": []}
        except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError, OverflowError, OSError) as exc:
            res = {"status": "error", "error": str(exc), "items": []}
    return {"name": source["name"], "group": group, "adapter": adapter, "fallback_query": source.get("fallback_query", ""), **res}


def run_prefetch(
    whitelist: dict[str, Any],
    window: dict[str, Any],
    target_date: str,
    *,
    session: requests.Session | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Run concurrent prefetch across all configured whitelist sources."""
    groups = [
        "frontier_models",
        "team_cloud_agents",
        "super_personal_agents",
        "coding_agents",
        "infra_memory_ecosystem",
        "aggregators_hard_data",
    ]
    tasks: list[tuple[str, dict[str, Any]]] = []
    for grp in groups:
        for src in whitelist.get(grp, []):
            tasks.append((grp, src))

    limiter = DomainLimiter(per_host=2)
    own_session = session is None
    sess = session or requests.Session()
    try:
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
            results = list(pool.map(lambda pair: _fetch_one(pair[1], pair[0], window, sess, limiter), tasks))
    finally:
        if own_session:
            sess.close()

    snapshot: dict[str, Any] | None = None
    for res in results:
        if res["adapter"] == "openrouter_api" and res.get("snapshot_models"):
            snapshot = {
                "version": "2.0",
                "date": target_date,
                "sources": {
                    "openrouter": {
                        "observed_at": res.get("observed_at", datetime.now(SHANGHAI).isoformat()),
                        "url": "https://openrouter.ai/api/v1/models",
                        "unit": "USD/Mtok",
                        "models": res.pop("snapshot_models"),
                    }
                },
            }
            break

    raw_payload = {
        "version": "2.0",
        "date": target_date,
        "window": window,
        "fetched_at": datetime.now(SHANGHAI).isoformat(),
        "sources": results,
    }
    return raw_payload, snapshot


def format_prefetch_digest(
    raw_payload: dict[str, Any],
    whitelist: dict[str, Any],
    target_date: str,
) -> str:
    """Render a compact, readable Markdown index for the AI editor."""
    from datetime import date as _date

    day = _date.fromisoformat(target_date)
    yesterday = (day - timedelta(days=1)).isoformat()

    group_titles = {
        "frontier_models": "一、前沿模型与权重/API",
        "team_cloud_agents": "二、团队协作与云端 Agent",
        "super_personal_agents": "三、Super Agent 与 Personal Agent",
        "coding_agents": "四、编程与研发 Agent",
        "infra_memory_ecosystem": "五、沙箱、记忆与工程生态",
        "aggregators_hard_data": "六、聚合对照面（AI HOT / HN / OpenRouter / Trending）",
    }
    by_group: dict[str, list[dict[str, Any]]] = defaultdict(list)
    fallback_needed: list[dict[str, Any]] = []
    for src in raw_payload.get("sources", []):
        by_group[src["group"]].append(src)
        if src["status"] != "ok":
            fallback_needed.append(src)

    lines = [
        f"# 预抓取候选索引 · {target_date}",
        f"- 窗口：`{raw_payload['window']['start']}` ~ `{raw_payload['window']['end']}`（`inclusive_start={raw_payload['window']['inclusive_start']}`）",
        "",
    ]

    for grp, heading in group_titles.items():
        lines.append(f"## {heading}")
        for src in by_group.get(grp, []):
            items = src.get("items") or []
            status = src["status"]
            err = f" ({src['error']})" if src.get("error") else ""
            lines.append(f"### {src['name']} [{status}]{err} — {len(items)} 条")
            cap = MAX_DIGEST_ITEMS.get(src["adapter"], DEFAULT_MAX_ITEMS)
            for item in items[:cap]:
                pub = item.get("published_at") or "unknown"
                prec = item.get("precision", "unknown")
                snip = item.get("snippet", "")
                title = item.get("title", "").replace("\n", " ")
                url = item.get("url", "")
                lines.append(f"- [{title}]({url}) | `time={pub}` ({prec}) | {snip}")
            if len(items) > cap:
                lines.append(f"- *已省略 {len(items) - cap} 条，完整列表见 `prefetch_raw.json`*")
        lines.append("")

    lines.append("## 七、覆盖不全 / 需搜索兜底清单")
    if not fallback_needed:
        lines.append("- 所有预抓源均成功返回内容。")
    else:
        for src in fallback_needed:
            q = (src.get("fallback_query") or "").replace("{date}", target_date).replace("{yesterday}", yesterday)
            lines.append(f"- **{src['name']}** (`{src['status']}`: {src.get('error', '需主动检索')}) → 建议搜索：`{q}`")

    lines.extend(["", "## 八、4 组开放搜索词（请逐组执行补全）"])
    for key, queries in (whitelist.get("open_search_queries") or {}).items():
        lines.append(f"### {key}")
        for q in queries:
            lines.append(f"- `{q.replace('{date}', target_date).replace('{yesterday}', yesterday)}`")

    return "\n".join(lines).strip() + "\n"
