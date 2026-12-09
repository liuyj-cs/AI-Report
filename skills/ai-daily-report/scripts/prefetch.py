#!/usr/bin/env python3
"""Concurrent deterministic pre-fetcher and tiered digest builder for AIReport v2.0."""
from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
import html as html_lib
import os
import re
import threading
from typing import Any
from urllib.parse import urljoin, urlparse
import xml.etree.ElementTree as ET

from bs4 import BeautifulSoup
import requests

from report_history import (
    EVENT_DEDUP_DAYS,
    INTERVIEW_DEDUP_DAYS,
    PRODUCT_CHURN_DAYS,
    REPO_COOLDOWN_DAYS,
    SECTION_LABELS,
    match_recent_url,
    repo_seen_within_cooldown,
)
from time_window import SHANGHAI, check_timestamp_in_window, parse_aware_shanghai

DEFAULT_TIMEOUT = 15
USER_AGENT = "AIReport/2.0 (+https://github.com/codex/aireport)"
MAX_WORKERS = 8
MAX_IN_WINDOW_PER_SOURCE = {
    "hn_api": 50,
    "hn_show_api": 30,
    "aihot_api": 60,
}
DEFAULT_MAX_IN_WINDOW = 20
DEFAULT_MAX_RECENT_CANDIDATES = 8
AGGREGATOR_ADAPTERS = {"aihot_api", "hn_api", "hn_show_api"}
AIHOT_LOW_PRIORITY_CATEGORIES = {"tip", "opinion"}
NON_PUBLICATION_TIME_WARNINGS = {
    "atom_updated": "atom_updated，修订旧文亦会刷新",
    "release_created": "release_created，需核对正式发布时间",
    "repo_pushed": "repo_pushed，代码推送不等于新发版",
    "repo_updated": "repo_updated，仓库元数据变动不等于新发版",
    "model_modified": "model_modified，编辑模型卡亦会刷新",
    "discovered_time": "discovered_time，聚合收录时间，非原始发布时刻",
}

SHELL_MARKERS = (
    "<title>just a moment",
    "cf-error-details",
    "please enable javascript",
    "enable javascript and cookies",
    "access denied",
)

_MONTH_MAP = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}

_HTML_DATE_RE = re.compile(
    r"(\d{4}-\d{2}-\d{2}"
    r"|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{4}"
    r"|\d{1,2}(?:st|nd|rd|th)?\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?,?\s+\d{4}"
    r"|\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日)",
    re.I,
)
_MONTH_ONLY_RE = re.compile(
    r"^(?:(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?\s+\d{4}|\d{4}\s*年\s*\d{1,2}\s*月)$",
    re.I,
)
_AUTO_BUILD_TAG_RE = re.compile(r"(?:^(?:.*-)?dev-latest$|canary|\.dev\d{6,}|nightly)", re.I)
_SHOW_HN_AI_RE = re.compile(
    r"\b(ai|llm|llms|gpt|claude|gemini|agent|agents|agentic|mcp|sandbox|rag|prompt|model|models|"
    r"inference|coding|workspace|copilot|voice|openai|anthropic|deepseek|qwen|gguf|wasm|eval|benchmark|harness)\b",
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


def _normalize_date_str(raw: str | None) -> str | None:
    """Normalize human or ISO date strings (without time) into YYYY-MM-DD."""
    if not raw or not isinstance(raw, str):
        return None
    val = _clean_text(raw)
    if not val or _MONTH_ONLY_RE.fullmatch(val):
        return None
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", val):
        try:
            return date.fromisoformat(val).isoformat()
        except ValueError:
            return None
    cn_match = re.fullmatch(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日", val)
    if cn_match:
        try:
            return date(int(cn_match.group(1)), int(cn_match.group(2)), int(cn_match.group(3))).isoformat()
        except ValueError:
            return None
    cleaned = re.sub(r"(\d+)(?:st|nd|rd|th)\b", r"\1", val, flags=re.I)
    m1 = re.fullmatch(r"([A-Za-z]+)\.?\s+(\d{1,2}),?\s+(\d{4})", cleaned)
    if m1:
        mon = _MONTH_MAP.get(m1.group(1).lower())
        if mon:
            try:
                return date(int(m1.group(3)), mon, int(m1.group(2))).isoformat()
            except ValueError:
                return None
    m2 = re.fullmatch(r"(\d{1,2})\s+([A-Za-z]+)\.?,?\s+(\d{4})", cleaned)
    if m2:
        mon = _MONTH_MAP.get(m2.group(2).lower())
        if mon:
            try:
                return date(int(m2.group(3)), mon, int(m2.group(1))).isoformat()
            except ValueError:
                return None
    return None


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
    channel_items = root.findall("./channel/item")
    if channel_items:
        for node in channel_items:
            title = _clean_text(node.findtext("title") or "")
            link = _clean_text(node.findtext("link") or "")
            pub = _parse_any_dt(_first_xml_text(node, ("pubDate", "{http://purl.org/dc/elements/1.1/}date")))
            desc = _clean_text(BeautifulSoup(node.findtext("description") or "", "html.parser").get_text())
            if title and link:
                items.append(
                    {
                        "title": title,
                        "url": link,
                        "published_at": pub,
                        "precision": "exact" if pub else "unknown",
                        "time_basis": "rss_pubdate" if pub else "unknown",
                        "snippet": desc[:220],
                    }
                )
    else:
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        entries = root.findall("atom:entry", ns) or root.findall("entry")
        for node in entries:
            title = _clean_text(_first_xml_text(node, ("atom:title", "title"), ns))
            link_el = _first_xml_child(node, ("atom:link[@rel='alternate']", "atom:link", "link"), ns)
            link = (link_el.attrib.get("href") or _clean_text(link_el.text or "")).strip() if link_el is not None else ""
            pub_exact = _parse_any_dt(_first_xml_text(node, ("atom:published", "published"), ns))
            if pub_exact:
                pub, time_basis = pub_exact, "atom_published"
            else:
                upd = _parse_any_dt(_first_xml_text(node, ("atom:updated", "updated"), ns))
                pub, time_basis = (upd, "atom_updated") if upd else (None, "unknown")
            summ = _clean_text(
                BeautifulSoup(_first_xml_text(node, ("atom:summary", "atom:content", "summary", "content"), ns), "html.parser").get_text()
            )
            if title and link:
                items.append(
                    {
                        "title": title,
                        "url": link,
                        "published_at": pub,
                        "precision": "exact" if pub else "unknown",
                        "time_basis": time_basis,
                        "snippet": summ[:220],
                    }
                )
    return {"status": "ok", "items": items}


def _strip_md_inline(text: str) -> str:
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"[*_`#>]+", " ", text)
    return _clean_text(text)


def _fetch_markdown_changelog(source: dict[str, Any], session: requests.Session, limiter: DomainLimiter) -> dict[str, Any]:
    url = source["url"]
    resp = _http_get(session, limiter, url)
    if resp.status_code != 200:
        return {"status": "error", "error": f"HTTP {resp.status_code}", "items": []}
    raw = resp.text or ""
    lower = raw.lower()
    if any(marker in lower for marker in SHELL_MARKERS):
        return {"status": "shell_needs_search", "error": "Cloudflare or JS shell detected", "items": []}

    canonical_url = re.sub(r"\.md$", "", url)
    date_blocks: list[tuple[str | None, str, list[str]]] = []
    curr_date: str | None = None
    curr_prec = "unknown"
    curr_lines: list[str] = []
    started = False

    for raw_line in raw.splitlines():
        stripped = raw_line.strip()
        bold_match = re.fullmatch(r"\*\*([^*]+?)\*\*", stripped)
        if bold_match:
            inner = _clean_text(bold_match.group(1))
            iso_day = _normalize_date_str(inner)
            is_month_only = bool(_MONTH_ONLY_RE.fullmatch(inner))
            if iso_day or is_month_only:
                if started and curr_lines:
                    date_blocks.append((curr_date, curr_prec, curr_lines))
                curr_date = iso_day if iso_day else inner
                curr_prec = "date_hint" if iso_day else "month_only"
                curr_lines = []
                started = True
                continue
        if started:
            curr_lines.append(raw_line)

    if started and curr_lines:
        date_blocks.append((curr_date, curr_prec, curr_lines))

    items: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()
    for block_date, block_prec, block_lines in date_blocks:
        if len(items) >= 35:
            break
        # Split into H2 sections when present (e.g. Dust / Devin), else treat block as one entry.
        sub_blocks: list[tuple[str | None, list[str]]] = []
        sub_title: str | None = None
        sub_lines: list[str] = []
        for ln in block_lines:
            h2 = re.match(r"^##\s+(.+?)\s*$", ln.strip())
            if h2:
                if sub_title is not None or sub_lines:
                    sub_blocks.append((sub_title, sub_lines))
                sub_title = _strip_md_inline(h2.group(1))
                sub_lines = []
            else:
                sub_lines.append(ln)
        if sub_title is not None or sub_lines:
            sub_blocks.append((sub_title, sub_lines))

        for stitle, slines in sub_blocks:
            if len(items) >= 35:
                break
            content_lines = [
                ln.strip()
                for ln in slines
                if ln.strip() and not ln.strip().startswith(">")
            ]
            title = stitle or ""
            body_lines = content_lines
            if title and content_lines:
                first_h3 = re.match(r"^###\s+(.+?)\s*$", content_lines[0])
                if first_h3:
                    title = f"{title}: {_strip_md_inline(first_h3.group(1))}"
                    body_lines = content_lines[1:]
            elif not title and content_lines:
                title = _strip_md_inline(content_lines[0])
                body_lines = content_lines[1:]
            if not title:
                continue
            key = (canonical_url, str(block_date or ""), title[:120])
            if key in seen_pairs:
                continue
            seen_pairs.add(key)
            snippet_src = " ".join(_strip_md_inline(x) for x in body_lines) or title
            items.append(
                {
                    "title": title[:120],
                    "url": canonical_url,
                    "published_at": block_date if block_prec == "date_hint" else None,
                    "precision": block_prec,
                    "time_basis": "changelog_date" if block_prec == "date_hint" else ("changelog_month" if block_prec == "month_only" else "unknown"),
                    "snippet": (f"[{block_date}] {snippet_src}" if block_prec == "month_only" and block_date else snippet_src)[:220],
                }
            )

    if not items:
        return {
            "status": "shell_needs_search",
            "error": "No dated changelog sections found in Markdown",
            "items": [],
        }
    if not any(it.get("precision") == "date_hint" for it in items):
        return {
            "status": "month_only_needs_search",
            "error": "Changelog provides month-level dates only; verify exact day via search",
            "items": items[:10],
        }
    return {"status": "ok", "items": items}


def _extract_html_date(node: Any, fallback_text: str) -> tuple[str | None, str, str]:
    time_tag = node.find("time") if hasattr(node, "find") else None
    if time_tag is not None:
        raw_attr = (time_tag.get("datetime") or _clean_text(time_tag.get_text(" "))).strip()
        iso_day = _normalize_date_str(raw_attr)
        if iso_day:
            return iso_day, "date_hint", "html_time"
        dt_attr = _parse_any_dt(raw_attr)
        if dt_attr:
            return dt_attr, "exact", "html_time"
    match = _HTML_DATE_RE.search(fallback_text)
    if match:
        raw_hit = match.group(1)
        return (_normalize_date_str(raw_hit) or raw_hit), "date_hint", "html_text_date"
    return None, "unknown", "unknown"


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
        pub, precision, time_basis = _extract_html_date(article, article_text)
        seen_urls.add(full_url)
        items.append(
            {
                "title": title[:120],
                "url": full_url,
                "published_at": pub,
                "precision": precision,
                "time_basis": time_basis,
                "snippet": article_text[:220],
            }
        )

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
            pub, precision, time_basis = _extract_html_date(block, title)
            seen_urls.add(full_url)
            items.append(
                {
                    "title": title[:120],
                    "url": full_url,
                    "published_at": pub,
                    "precision": precision,
                    "time_basis": time_basis,
                    "snippet": title[:220],
                }
            )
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
            pub, precision, time_basis = _extract_html_date(scope, scope_text)
            seen_urls.add(full_url)
            items.append(
                {
                    "title": title[:120],
                    "url": full_url,
                    "published_at": pub,
                    "precision": precision,
                    "time_basis": time_basis,
                    "snippet": scope_text[:220],
                }
            )

    if not items:
        return {
            "status": "shell_needs_search",
            "error": "No extractable entries found in HTML",
            "items": [{"title": source["name"], "url": url, "published_at": None, "precision": "unknown", "snippet": text[:240]}],
        }
    if not source.get("allow_undated_html") and not any(it.get("published_at") for it in items):
        return {
            "status": "undated_needs_search",
            "error": "HTML entries lack timestamps; verify via search",
            "items": items[:8],
        }
    return {"status": "ok", "items": items}


def _github_headers() -> dict[str, str]:
    headers = {"Accept": "application/vnd.github+json"}
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _fetch_github_releases(source: dict[str, Any], session: requests.Session, limiter: DomainLimiter) -> dict[str, Any]:
    repo = source["repo"]
    url = f"https://api.github.com/repos/{repo}/releases?per_page=15"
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

    include_auto_builds = bool(source.get("include_prereleases", False))
    items = []
    for rel in data:
        if not isinstance(rel, dict):
            continue
        tag = str(rel.get("tag_name") or "").strip()
        name = str(rel.get("name") or tag).strip()
        if not include_auto_builds and (_AUTO_BUILD_TAG_RE.search(tag) or _AUTO_BUILD_TAG_RE.search(name)):
            continue
        pub_exact = _parse_any_dt(rel.get("published_at"))
        if pub_exact:
            pub, time_basis = pub_exact, "release_published"
        else:
            created = _parse_any_dt(rel.get("created_at"))
            pub, time_basis = (created, "release_created") if created else (None, "unknown")
        body = _clean_text(rel.get("body") or "")
        items.append(
            {
                "title": f"{repo} {name}".strip(),
                "url": rel.get("html_url") or f"https://github.com/{repo}/releases",
                "published_at": pub,
                "precision": "exact" if pub else "unknown",
                "time_basis": time_basis,
                "snippet": body[:220],
            }
        )
        if len(items) >= 8:
            break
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
        pushed = _parse_any_dt(repo.get("pushed_at"))
        if pushed:
            pub, time_basis = pushed, "repo_pushed"
        else:
            updated = _parse_any_dt(repo.get("updated_at"))
            pub, time_basis = (updated, "repo_updated") if updated else (None, "unknown")
        items.append(
            {
                "title": repo.get("full_name", ""),
                "url": repo.get("html_url", ""),
                "published_at": pub,
                "precision": "exact" if pub else "unknown",
                "time_basis": time_basis,
                "snippet": _clean_text(repo.get("description") or "")[:220],
            }
        )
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
        created = _parse_any_dt(model.get("createdAt"))
        if created:
            pub, time_basis = created, "model_created"
        else:
            modified = _parse_any_dt(model.get("lastModified"))
            pub, time_basis = (modified, "model_modified") if modified else (None, "unknown")
        tags = ", ".join(model.get("tags", [])[:5]) if isinstance(model.get("tags"), list) else ""
        items.append(
            {
                "title": mid,
                "url": f"https://huggingface.co/{mid}",
                "published_at": pub,
                "precision": "exact" if pub else "unknown",
                "time_basis": time_basis,
                "snippet": f"pipeline={model.get('pipeline_tag', '')} tags={tags}"[:220],
            }
        )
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
            pub_iso = _parse_any_dt(pub_raw)
            disc_iso = _parse_any_dt(disc_raw)
            sort_iso = pub_iso or disc_iso
            precision = "exact" if pub_iso else ("inferred" if disc_iso else "unknown")
            time_basis = "post_time" if pub_iso else ("discovered_time" if disc_iso else "unknown")
            if sort_iso:
                dt = parse_aware_shanghai(sort_iso, "aihot_sort")
                if earliest_sort_dt is None or dt < earliest_sort_dt:
                    earliest_sort_dt = dt
                in_start = (dt >= win_start) if inclusive else (dt > win_start)
                if not in_start or dt > win_end:
                    continue
            links = row.get("links") if isinstance(row.get("links"), dict) else {}
            orig = links.get("original") or row.get("url") or ""
            title = _clean_text(row.get("title") or "")
            raw_orig_title = _clean_text(row.get("originalTitle") or "")
            src_obj = row.get("source") if isinstance(row.get("source"), dict) else {}
            source_name = _clean_text(src_obj.get("name") or row.get("sourceName") or "")
            category = _clean_text(row.get("category") or "").lower()
            raw_score = row.get("score")
            score = raw_score if isinstance(raw_score, (int, float)) and not isinstance(raw_score, bool) else None
            rec: dict[str, Any] = {
                "title": title,
                "url": orig,
                "published_at": sort_iso,
                "precision": precision,
                "time_basis": time_basis,
                "snippet": _clean_text(row.get("summary") or source_name or "")[:220],
            }
            if disc_iso:
                rec["discovered_at"] = disc_iso
            if raw_orig_title and raw_orig_title.lower() != title.lower():
                rec["original_title"] = raw_orig_title[:160]
            if source_name:
                rec["source_name"] = source_name[:100]
            if category:
                rec["category"] = category
            if score is not None:
                rec["score"] = score
            items.append(rec)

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


def _load_hn_stories(url: str, limit: int, session: requests.Session, limiter: DomainLimiter) -> dict[str, Any]:
    resp = _http_get(session, limiter, url)
    if resp.status_code != 200:
        return {"status": "error", "error": f"HN HTTP {resp.status_code}", "items": []}
    try:
        story_raw = resp.json()
    except ValueError:
        return {"status": "error", "error": "HN invalid JSON", "items": []}
    if not isinstance(story_raw, list):
        return {"status": "error", "error": "HN malformed story list", "items": []}
    story_ids = story_raw[:limit]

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
                "time_basis": "hn_submit" if pub else "unknown",
                "snippet": f"score={obj.get('score', 0)} comments={obj.get('descendants', 0)} hn=https://news.ycombinator.com/item?id={sid}",
                "_text": _clean_text(obj.get("text") or ""),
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


def _fetch_hn(source: dict[str, Any], session: requests.Session, limiter: DomainLimiter) -> dict[str, Any]:
    res = _load_hn_stories(source["url"], 50, session, limiter)
    for item in res.get("items", []):
        item.pop("_text", None)
    return res


def _fetch_hn_show(source: dict[str, Any], session: requests.Session, limiter: DomainLimiter) -> dict[str, Any]:
    res = _load_hn_stories(source["url"], 40, session, limiter)
    if res["status"] == "error":
        return res
    filtered = []
    for item in res.get("items", []):
        extra_text = item.pop("_text", "")
        haystack = f"{item['title']} {item['url']} {extra_text}"
        if _SHOW_HN_AI_RE.search(haystack):
            filtered.append(item)
    res["items"] = filtered
    return res


def _canonicalize_openrouter_pricing(pricing: dict[str, Any]) -> tuple[dict[str, Any], str | None]:
    """Normalize time-of-day off-peak overrides to standard peak pricing while ignoring long-context surcharges."""
    overrides = pricing.get("overrides")
    if not isinstance(overrides, list):
        return pricing, None
    time_ovs: list[tuple[float, dict[str, Any]]] = []
    for ov in overrides:
        if not isinstance(ov, dict):
            continue
        if ov.get("min_prompt_tokens") or ov.get("max_prompt_tokens"):
            continue
        if not any(k in ov for k in ("utc_start", "utc_end", "utc_days")):
            continue
        try:
            p_val = float(ov["prompt"])
        except (KeyError, TypeError, ValueError):
            continue
        time_ovs.append((p_val, ov))
    if not time_ovs:
        return pricing, None
    rates = {round(p, 12) for p, _ in time_ovs}
    base_p: float | None = None
    try:
        base_p = round(float(pricing["prompt"]), 12)
    except (KeyError, TypeError, ValueError):
        pass
    if len(rates) > 1 or (base_p is not None and base_p not in rates):
        _, peak_ov = max(time_ovs, key=lambda pair: pair[0])
        return {**pricing, **peak_ov}, "standard_peak"
    return pricing, None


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

    tracked_prefixes = tuple(str(p) for p in (source.get("tracked_prefixes") or []) if p)
    exclude_suffixes = tuple(str(s) for s in (source.get("exclude_suffixes") or []) if s)

    models: list[dict[str, Any]] = []
    for row in data:
        if not isinstance(row, dict):
            continue
        model_id = str(row.get("id") or "").strip()
        if not model_id:
            continue
        if tracked_prefixes and not model_id.startswith(tracked_prefixes):
            continue
        if exclude_suffixes and model_id.endswith(exclude_suffixes):
            continue
        raw_pricing = row.get("pricing") or {}
        if not isinstance(raw_pricing, dict):
            continue
        pricing, pricing_basis = _canonicalize_openrouter_pricing(raw_pricing)
        try:
            inp = round(float(pricing["prompt"]) * 1_000_000, 6)
            out = round(float(pricing["completion"]) * 1_000_000, 6)
        except (KeyError, TypeError, ValueError):
            continue
        if inp < 0 or out < 0:
            continue
        entry: dict[str, Any] = {
            "model": model_id,
            "input_price_per_mtok": inp,
            "output_price_per_mtok": out,
            "unit": "USD/Mtok",
        }
        for raw_key, out_key in (
            ("input_cache_read", "cache_read_price_per_mtok"),
            ("input_cache_write", "cache_write_price_per_mtok"),
        ):
            if raw_key in pricing and pricing[raw_key] is not None:
                try:
                    c_val = round(float(pricing[raw_key]) * 1_000_000, 6)
                except (TypeError, ValueError):
                    continue
                if c_val >= 0:
                    entry[out_key] = c_val
        if pricing_basis:
            entry["pricing_basis"] = pricing_basis
        models.append(entry)

    if not models:
        return {"status": "error", "error": "OpenRouter returned 0 pricing models", "items": [], "snapshot_models": []}
    return {
        "status": "ok",
        "items": [
            {
                "title": f"OpenRouter loaded {len(models)} tracked model pricing rows",
                "url": "https://openrouter.ai/models",
                "published_at": datetime.now(SHANGHAI).isoformat(),
                "precision": "exact",
                "snippet": "Snapshot saved to hard_data_snapshot.json",
            }
        ],
        "snapshot_models": models,
        "observed_at": datetime.now(SHANGHAI).isoformat(),
    }


def _fetch_one(source: dict[str, Any], group: str, window: dict[str, Any], session: requests.Session, limiter: DomainLimiter) -> dict[str, Any]:
    adapter = source["adapter"]
    if adapter == "search_only":
        res: dict[str, Any] = {"status": "search_only", "items": []}
    else:
        try:
            if adapter == "rss":
                res = _fetch_rss(source, session, limiter)
            elif adapter == "markdown_changelog":
                res = _fetch_markdown_changelog(source, session, limiter)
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
            elif adapter == "hn_show_api":
                res = _fetch_hn_show(source, session, limiter)
            elif adapter == "openrouter_api":
                res = _fetch_openrouter(source, session, limiter)
            else:
                res = {"status": "error", "error": f"Unknown adapter {adapter}", "items": []}
        except (requests.RequestException, ValueError, TypeError, KeyError, AttributeError, OverflowError, OSError) as exc:
            res = {"status": "error", "error": str(exc), "items": []}
    out = {
        "name": source["name"],
        "group": group,
        "adapter": adapter,
        "fallback_query": source.get("fallback_query", ""),
        **res,
    }
    if source.get("focus_note"):
        out["focus_note"] = str(source["focus_note"])
    if source.get("allow_undated_html"):
        out["allow_undated_html"] = True
    return out


GROUP_ORDER = (
    "team_cloud_agents",
    "super_personal_agents",
    "frontier_models",
    "coding_agents",
    "infra_memory_ecosystem",
    "aggregators_hard_data",
)

GROUP_TITLES = {
    "team_cloud_agents": "团队协作与云端 Agent",
    "super_personal_agents": "Super Agent 与 Personal Agent",
    "frontier_models": "中美前沿模型与权重/API",
    "coding_agents": "编程与研发 Agent（仅选编重大机制变化）",
    "infra_memory_ecosystem": "沙箱、记忆与工程生态",
    "aggregators_hard_data": "聚合与早期黑马发现（AI HOT / HN / Show HN / Trending）",
}


def run_prefetch(
    whitelist: dict[str, Any],
    window: dict[str, Any],
    target_date: str,
    *,
    session: requests.Session | None = None,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """Run concurrent prefetch across all configured whitelist sources."""
    tasks: list[tuple[str, dict[str, Any]]] = []
    for grp in GROUP_ORDER:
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


def _extract_github_slug(url: str) -> str | None:
    parsed = urlparse(url or "")
    if parsed.netloc.lower() != "github.com":
        return None
    parts = [p for p in parsed.path.strip("/").split("/") if p]
    if len(parts) == 2:
        return f"{parts[0]}/{parts[1]}"
    return None


def _item_calendar_date(item: dict[str, Any]) -> date | None:
    pub = item.get("published_at")
    if not pub or not isinstance(pub, str):
        return None
    iso_day = _normalize_date_str(pub)
    if iso_day:
        try:
            return date.fromisoformat(iso_day)
        except ValueError:
            return None
    try:
        return parse_aware_shanghai(pub, "digest_item").date()
    except ValueError:
        return None


def _effective_time_basis(item: dict[str, Any], adapter: str) -> str:
    basis = str(item.get("time_basis") or "").strip()
    if basis:
        return basis
    prec = str(item.get("precision") or "unknown")
    if adapter == "aihot_api":
        return "post_time" if prec == "exact" else ("discovered_time" if prec == "inferred" else "unknown")
    if adapter in {"hn_api", "hn_show_api"}:
        return "hn_submit" if prec == "exact" else "unknown"
    if adapter == "github_org":
        return "repo_pushed" if prec == "exact" else "unknown"
    return prec


def _format_time_tag(item: dict[str, Any], adapter: str) -> str:
    basis = _effective_time_basis(item, adapter)
    warn = NON_PUBLICATION_TIME_WARNINGS.get(basis)
    if warn:
        return f"⚠️{warn}"
    return basis


def _recent_url_badge(url: str, recent_history: dict[str, Any] | None) -> str:
    hit = match_recent_url(url, recent_history)
    if hit is None:
        return ""
    suffix = " 观察" if hit.get("is_watchlist") else ""
    short_title = str(hit.get("title") or "").replace("\n", " ").strip()[:28]
    title_part = f" {short_title}" if short_title else ""
    return f"[同链曾引:{hit['date']}{suffix}{title_part}] "


def _order_aihot_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep core news categories before tip/opinion without deleting any item."""
    core: list[dict[str, Any]] = []
    deprioritized: list[dict[str, Any]] = []
    for item in items:
        cat = str(item.get("category") or "").lower()
        if cat in AIHOT_LOW_PRIORITY_CATEGORIES:
            deprioritized.append(item)
        else:
            core.append(item)
    return core + deprioritized


def _format_aggregator_item(item: dict[str, Any], adapter: str, recent_history: dict[str, Any] | None) -> str:
    pub = item.get("published_at") or "unknown"
    time_tag = _format_time_tag(item, adapter)
    title = str(item.get("title") or "").replace("\n", " ")
    url = str(item.get("url") or "")
    snip = str(item.get("snippet") or "")
    prefix_parts: list[str] = []
    recent_badge = _recent_url_badge(url, recent_history)
    if recent_badge:
        prefix_parts.append(recent_badge.strip())
    cat = str(item.get("category") or "").strip()
    if cat:
        prefix_parts.append(f"[{cat}]")
    source_name = str(item.get("source_name") or "").strip()
    if source_name:
        prefix_parts.append(f"[{source_name}]")
    prefix = (" ".join(prefix_parts) + " ") if prefix_parts else ""
    orig_title = str(item.get("original_title") or "").replace("\n", " ").strip()
    orig_part = f" ｜ 原题: {orig_title}" if orig_title else ""
    score = item.get("score")
    score_part = f" score={score}" if isinstance(score, (int, float)) and not isinstance(score, bool) else ""
    return f"- {prefix}[{title}]({url}){orig_part} | `time={pub}` ({time_tag}{score_part}) | {snip}"


_CN_NUMS = ("一", "二", "三", "四", "五", "六", "七", "八", "九", "十")


def _sec_heading(idx: int, title: str) -> str:
    num = _CN_NUMS[idx - 1] if 1 <= idx <= len(_CN_NUMS) else str(idx)
    return f"## {num}、{title}"


def _format_recent_history_section(recent_history: dict[str, Any], sec_idx: int) -> list[str]:
    lines = ["", _sec_heading(sec_idx, "近期已报道索引（跨日去重与高频追踪提醒，严禁旧闻复读）")]
    scanned = recent_history.get("scanned_dates") or []
    missing_7d = recent_history.get("missing_dates_7d") or []
    unreadable = recent_history.get("unreadable_dates") or []
    if not scanned:
        lines.append("- 目标日期前 30 日内暂无正式日报归档，跨日排重请结合一手首发日期核验。")
        return lines

    cov = f"- 已扫描正式归档 {len(scanned)} 份（`{scanned[0]}` ~ `{scanned[-1]}`）"
    if missing_7d:
        cov += f"；近 {PRODUCT_CHURN_DAYS} 日缺失归档：{', '.join(missing_7d)}（缺失日不代表无事件）"
    if unreadable:
        cov += f"；损坏跳过：{', '.join(unreadable)}"
    lines.append(cov)

    prod_days = recent_history.get("agent_product_days_7d") or {}
    frequent = sorted(
        (
            (len(rec.get("dates") or []), rec.get("label", key), rec.get("dates") or [])
            for key, rec in prod_days.items()
            if isinstance(rec, dict) and len(rec.get("dates") or []) >= 2
        ),
        key=lambda row: (-row[0], row[1].lower()),
    )
    if frequent:
        freq_text = "；".join(f"{label}（{cnt} 天，最近 {dates[-1]}）" for cnt, label, dates in frequent[:12])
        lines.append(f"- **近 {PRODUCT_CHURN_DAYS} 日高频追踪产品**：{freq_text}（常规小补丁/日常 beta 请跳过，仅在出现新机制或里程碑时再报）")

    entries = recent_history.get("entries") or []
    recent_7d = [e for e in entries if isinstance(e.get("days_ago"), int) and 0 < e["days_ago"] <= PRODUCT_CHURN_DAYS]
    older_horizon = [
        e
        for e in entries
        if isinstance(e.get("days_ago"), int)
        and (
            (PRODUCT_CHURN_DAYS < e["days_ago"] <= EVENT_DEDUP_DAYS)
            or (e.get("section") == "interviews" and EVENT_DEDUP_DAYS < e["days_ago"] <= INTERVIEW_DEDUP_DAYS)
        )
    ]

    if recent_7d:
        lines.append(f"### 近 {PRODUCT_CHURN_DAYS} 日已报道条目（含观察清单，共 {len(recent_7d)} 条）")
        for entry in recent_7d:
            sec_lbl = SECTION_LABELS.get(str(entry.get("section")), str(entry.get("section")))
            title = str(entry.get("title") or "").replace("\n", " ")
            lines.append(f"- `{entry['date']}` [{sec_lbl}] {title}")

    if older_horizon:
        lines.append(
            f"### 更早期窗口内已报道条目（8–{EVENT_DEDUP_DAYS} 日全栏目，15–{INTERVIEW_DEDUP_DAYS} 日访谈，共 {len(older_horizon)} 条）"
        )
        for entry in older_horizon:
            sec_lbl = SECTION_LABELS.get(str(entry.get("section")), str(entry.get("section")))
            title = str(entry.get("title") or "").replace("\n", " ")
            lines.append(f"- `{entry['date']}` [{sec_lbl}] {title}")

    repos = recent_history.get("repos") or {}
    if repos:
        repo_list = sorted(
            ((rec["dates"][-1], rec.get("slug", key)) for key, rec in repos.items() if isinstance(rec, dict) and rec.get("dates")),
            reverse=True,
        )
        if repo_list:
            repo_text = "、".join(f"`{slug}` ({last_day})" for last_day, slug in repo_list[:30])
            lines.append(f"- **近 {REPO_COOLDOWN_DAYS} 日工程栏已录仓库**：{repo_text}")

    return lines


def format_prefetch_digest(
    raw_payload: dict[str, Any],
    whitelist: dict[str, Any],
    target_date: str,
    *,
    hard_data_deltas: list[dict[str, Any]] | None = None,
    recent_history: dict[str, Any] | None = None,
) -> str:
    """Render a tiered, provenance-preserving Markdown candidate digest for the AI editor."""
    day = date.fromisoformat(target_date)
    yesterday = (day - timedelta(days=1)).isoformat()
    window = raw_payload["window"]

    direct_in_window_by_group: dict[str, list[tuple[dict[str, Any], list[dict[str, Any]]]]] = defaultdict(list)
    aggregator_in_window: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
    recent_by_group: dict[str, list[tuple[dict[str, Any], list[dict[str, Any]]]]] = defaultdict(list)
    fallback_needed: list[dict[str, Any]] = []
    quiet_sources: list[str] = []

    for src in raw_payload.get("sources", []):
        grp = src["group"]
        adapter = src["adapter"]
        status = src["status"]
        if status != "ok":
            fallback_needed.append(src)
        if adapter == "openrouter_api":
            continue

        items = src.get("items") or []
        tier1: list[dict[str, Any]] = []
        tier2: list[dict[str, Any]] = []
        max_age_days = 13 if grp == "infra_memory_ecosystem" else 6

        for item in items:
            prec = item.get("precision", "unknown")
            pub = item.get("published_at")
            if prec in {"exact", "inferred"} and pub and check_timestamp_in_window(pub, window, "digest") is None:
                tier1.append(item)
                continue
            item_day = _item_calendar_date(item)
            if item_day is not None and (day - timedelta(days=max_age_days)) <= item_day <= day:
                # Keep date-only hints and recent engineering/interview candidates without flooding old posts
                if prec == "date_hint" or grp == "infra_memory_ecosystem":
                    tier2.append(item)
                continue
            if src.get("allow_undated_html") or prec == "month_only":
                tier2.append(item)

        if tier1:
            if adapter in AGGREGATOR_ADAPTERS:
                aggregator_in_window.append((src, tier1))
            else:
                direct_in_window_by_group[grp].append((src, tier1))
        if tier2:
            recent_by_group[grp].append((src, tier2))
        if status == "ok" and not tier1 and not tier2:
            quiet_sources.append(f"{src['name']}（{len(items)} 条历史内容已折叠）")

    sec_idx = 1
    lines = [
        f"# 预抓取分级候选索引 · {target_date}",
        f"- 锁定窗口：`{window['start']}` ~ `{window['end']}`（`inclusive_start={window['inclusive_start']}`）",
        "",
        _sec_heading(sec_idx, "直连官方源窗口内命中（一手时间，仍须核对更新类型）"),
    ]

    any_direct = False
    for grp in GROUP_ORDER:
        entries = direct_in_window_by_group.get(grp) or []
        if not entries:
            continue
        any_direct = True
        lines.append(f"### {GROUP_TITLES.get(grp, grp)}")
        for src, matched in entries:
            cap = MAX_IN_WINDOW_PER_SOURCE.get(src["adapter"], DEFAULT_MAX_IN_WINDOW)
            note = f" — 关注：{src['focus_note']}" if src.get("focus_note") else ""
            lines.append(f"#### {src['name']} [{src['status']}] — 窗口内 {len(matched)} 条{note}")
            for item in matched[:cap]:
                pub = item.get("published_at") or "unknown"
                time_tag = _format_time_tag(item, src["adapter"])
                title = str(item.get("title") or "").replace("\n", " ")
                url = str(item.get("url") or "")
                snip = str(item.get("snippet") or "")
                badge = _recent_url_badge(url, recent_history)
                lines.append(f"- {badge}[{title}]({url}) | `time={pub}` ({time_tag}) | {snip}")
            if len(matched) > cap:
                lines.append(f"- *已省略其余 {len(matched) - cap} 条窗口内记录，详见 `prefetch_raw.json`*")
        lines.append("")
    if not any_direct:
        lines.extend(["- 本窗口内直连官方源暂无精确时间戳命中，请继续审阅下方聚合线索与日期候选。", ""])

    sec_idx += 1
    lines.append(_sec_heading(sec_idx, "聚合与社区线索（发帖/提交/收录时间，非一手首发时刻，入正稿前必做一跳首发日期核验）"))
    if not aggregator_in_window:
        lines.extend(["- 本窗口内聚合与社区源暂无命中。", ""])
    else:
        for src, matched in aggregator_in_window:
            adapter = src["adapter"]
            cap = MAX_IN_WINDOW_PER_SOURCE.get(adapter, DEFAULT_MAX_IN_WINDOW)
            ordered = _order_aihot_items(matched) if adapter == "aihot_api" else matched
            note = f" — 关注：{src['focus_note']}" if src.get("focus_note") else ""
            extra_hint = "（主类优先，`tip/opinion` 后排）" if adapter == "aihot_api" else ""
            lines.append(f"#### {src['name']} [{src['status']}] — 窗口内 {len(matched)} 条{extra_hint}{note}")
            for item in ordered[:cap]:
                lines.append(_format_aggregator_item(item, adapter, recent_history))
            if len(ordered) > cap:
                omitted = ordered[cap:]
                if adapter == "aihot_api":
                    omitted_low = sum(
                        1 for it in omitted if str(it.get("category") or "").lower() in AIHOT_LOW_PRIORITY_CATEGORIES
                    )
                    omitted_core = len(omitted) - omitted_low
                    lines.append(
                        f"- *已省略其余 {omitted_core} 条主类线索与 {omitted_low} 条 tip/opinion 线索，详见 `prefetch_raw.json`*"
                    )
                else:
                    lines.append(f"- *已省略其余 {len(omitted)} 条窗口内记录，详见 `prefetch_raw.json`*")
            lines.append("")

    sec_idx += 1
    lines.append(_sec_heading(sec_idx, "近 7 日日期候选、14 日工程长文与榜单新锐（入正稿前须核实时间）"))
    any_tier2 = False
    for grp in GROUP_ORDER:
        entries = recent_by_group.get(grp) or []
        if not entries:
            continue
        any_tier2 = True
        lines.append(f"### {GROUP_TITLES.get(grp, grp)}")
        for src, matched in entries:
            cap = 16 if src.get("allow_undated_html") else DEFAULT_MAX_RECENT_CANDIDATES
            lines.append(f"#### {src['name']} [{src['status']}] — 候选 {len(matched)} 条")
            for item in matched[:cap]:
                pub = item.get("published_at") or "unknown"
                time_tag = _format_time_tag(item, src["adapter"])
                title = str(item.get("title") or "").replace("\n", " ")
                url = str(item.get("url") or "")
                snip = str(item.get("snippet") or "")
                badges: list[str] = []
                recent_badge = _recent_url_badge(url, recent_history)
                if recent_badge:
                    badges.append(recent_badge.strip())
                if src.get("allow_undated_html"):
                    slug = _extract_github_slug(url)
                    if slug and repo_seen_within_cooldown(slug, recent_history, target_date=target_date) is None:
                        badges.append("[近30日工程栏未收录]")
                badge_str = (" ".join(badges) + " ") if badges else ""
                lines.append(f"- {badge_str}[{title}]({url}) | `time={pub}` ({time_tag}) | {snip}")
            if len(matched) > cap:
                lines.append(f"- *已省略其余 {len(matched) - cap} 条近期待核实记录*")
        lines.append("")
    if not any_tier2:
        lines.extend(["- 暂无近期待核实日期候选。", ""])

    sec_idx += 1
    lines.append(_sec_heading(sec_idx, "覆盖不全 / 重点追踪需搜索兜底清单"))
    if not fallback_needed:
        lines.append("- 所有预抓源均成功返回带时间内容。")
    else:
        for src in fallback_needed:
            q = (src.get("fallback_query") or "").replace("{date}", target_date).replace("{yesterday}", yesterday)
            focus = f" ｜ 关注重点：{src['focus_note']}" if src.get("focus_note") else ""
            reason = src.get("error") or "需主动检索核实"
            lines.append(f"- **{src['name']}** (`{src['status']}`: {reason}){focus} → 建议搜索：`{q}`")

    sec_idx += 1
    lines.extend(["", _sec_heading(sec_idx, "开放搜索词（含早期黑马首发雷达，请逐组执行）")])
    for key, queries in (whitelist.get("open_search_queries") or {}).items():
        lines.append(f"### {key}")
        for q in queries:
            lines.append(f"- `{q.replace('{date}', target_date).replace('{yesterday}', yesterday)}`")

    if hard_data_deltas is not None:
        sec_idx += 1
        changed = [d for d in hard_data_deltas if isinstance(d, dict) and d.get("status") == "changed" and d.get("model")]
        basis_reset = [d for d in hard_data_deltas if isinstance(d, dict) and d.get("status") == "basis_changed" and d.get("model")]
        lines.extend(["", _sec_heading(sec_idx, "核心路由模型池 OpenRouter 报价变动摘要")])
        lines.append(
            "- *说明：OpenRouter 反映平台当前头部/路由供应商报价（开源权重模型可能随第三方供应商挂单波动，定性“官方降价”前须核实厂商官网）。*"
        )
        if not changed and not basis_reset:
            lines.append("- 核心路由模型池今日无跨日价格变动（或尚无前日对比基线）。")
        else:
            for d in changed[:20]:
                pct_val = d.get("change_pct")
                pct_str = f" ({pct_val:+.2f}%)" if isinstance(pct_val, (int, float)) else ""
                lines.append(
                    f"- **changed** `{d.get('model')}` · `{d.get('metric', '')}`: {d.get('old_value')} → {d.get('new_value')} {d.get('unit', '')}{pct_str} "
                    f"(基线 {d.get('prev_date')} → {d.get('curr_date')})"
                )
            for d in basis_reset[:10]:
                lines.append(
                    f"- **basis_changed（仅可作 snapshot，禁写涨跌）** `{d.get('model')}` · `{d.get('metric', '')}`: 当前标准峰值价 {d.get('new_value')} {d.get('unit', '')}"
                )

    if recent_history is not None:
        sec_idx += 1
        lines.extend(_format_recent_history_section(recent_history, sec_idx))

    if quiet_sources:
        sec_idx += 1
        lines.extend(["", _sec_heading(sec_idx, "窗口内静默源汇总（历史旧文已自动折叠）")])
        lines.append("- " + "；".join(quiet_sources))

    return "\n".join(lines).strip() + "\n"
