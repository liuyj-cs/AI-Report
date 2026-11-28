import json

from prefetch import format_prefetch_digest, run_prefetch
from time_window import compute_daily_window


class FakeResponse:
    def __init__(self, status_code, *, text="", json_data=None, headers=None):
        self.status_code = status_code
        self.text = text
        self.content = text.encode("utf-8")
        self._json = json_data
        self.headers = headers or {}

    def json(self):
        if self._json is None:
            raise ValueError("not json")
        return self._json


class FakeSession:
    def __init__(self, handler):
        self.handler = handler

    def get(self, url, headers=None, timeout=15):
        return self.handler(url, headers, timeout)


def test_prefetch_handles_kortix_changelog_shell_429_and_aihot_partial():
    window = compute_daily_window("2026-11-28", "2026-11-28T07:06:14+08:00", prev_window_end=None)
    whitelist = {
        "frontier_models": [
            {"name": "Anthropic", "adapter": "html", "url": "https://www.anthropic.com/news", "fallback_query": "Anthropic {date}"},
        ],
        "team_cloud_agents": [
            {"name": "Kortix CompanyOS Changelog", "adapter": "html", "url": "https://kortix.com/changelog/releases", "fallback_query": "kortix {date}"},
            {"name": "OpenHands", "adapter": "github_releases", "repo": "OpenHands/OpenHands", "fallback_query": "openhands {date}"},
        ],
        "super_personal_agents": [],
        "coding_agents": [],
        "infra_memory_ecosystem": [],
        "aggregators_hard_data": [
            {"name": "AI HOT", "adapter": "aihot_api", "url": "https://aihot.virxact.com/api/v1/items?mode=all&window=7d&by=published&limit=100", "fallback_query": "aihot {date}"},
            {"name": "OpenRouter Pricing", "adapter": "openrouter_api", "url": "https://openrouter.ai/api/v1/models", "fallback_query": "openrouter {date}"},
        ],
        "open_search_queries": {"team_cloud_agents": ["multiplayer agent {yesterday} {date}"]},
    }

    def handler(url, _headers, _timeout):
        if "anthropic.com" in url:
            return FakeResponse(200, text="<html><head><title>Just a moment...</title></head><body>cf-error-details</body></html>")
        if "kortix.com/changelog" in url:
            html = "<html><body>" + " ".join(["padding"] * 40) + '<article><h2><a href="/changelog/v0.16.6">v0.16.6 Bigger plans, shared drives, and My Kortix</a></h2><span>2026-11-27</span></article></body></html>'
            return FakeResponse(200, text=html)
        if "github.com/repos/OpenHands" in url:
            return FakeResponse(429, text="rate limit")
        if "aihot.virxact.com" in url and "cursor=" not in url:
            return FakeResponse(
                200,
                headers={"Content-Type": "application/json"},
                json_data={
                    "items": [{"title": "Kortix v0.16.6", "publishedAt": "2026-11-27T20:00:00+08:00", "links": {"original": "https://kortix.com/changelog/releases"}}],
                    "page": {"hasMore": True, "nextCursor": "c2"},
                },
            )
        if "cursor=c2" in url:
            return FakeResponse(502, text="bad gateway")
        if "openrouter.ai" in url:
            return FakeResponse(
                200,
                headers={"Content-Type": "application/json"},
                json_data={"data": [{"id": "openai/gpt-6.2", "pricing": {"prompt": "0.000002", "completion": "0.00001"}}]},
            )
        raise AssertionError(f"unexpected url {url}")

    raw, snapshot = run_prefetch(whitelist, window, "2026-11-28", session=FakeSession(handler))
    by_name = {s["name"]: s for s in raw["sources"]}

    assert by_name["Anthropic"]["status"] == "shell_needs_search"
    assert by_name["OpenHands"]["status"] == "rate_limited"
    assert by_name["AI HOT"]["status"] == "partial"
    assert len(by_name["AI HOT"]["items"]) == 1
    assert by_name["Kortix CompanyOS Changelog"]["status"] == "ok"
    assert any("v0.16.6" in item["title"] for item in by_name["Kortix CompanyOS Changelog"]["items"])
    assert snapshot is not None
    assert snapshot["sources"]["openrouter"]["models"][0]["input_price_per_mtok"] == 2.0

    digest = format_prefetch_digest(raw, whitelist, "2026-11-28")
    assert "v0.16.6" in digest
    assert "Anthropic" in digest and "shell_needs_search" in digest
    assert "OpenHands" in digest and "rate_limited" in digest
    assert "multiplayer agent 2026-11-27 2026-11-28" in digest


def test_aihot_duplicate_cursor_breaks_loop_as_partial():
    window = compute_daily_window("2026-11-28", "2026-11-28T07:06:14+08:00", prev_window_end=None)
    whitelist = {
        "frontier_models": [],
        "team_cloud_agents": [],
        "super_personal_agents": [],
        "coding_agents": [],
        "infra_memory_ecosystem": [],
        "aggregators_hard_data": [
            {"name": "AI HOT", "adapter": "aihot_api", "url": "https://aihot.virxact.com/api/v1/items?mode=all&window=7d&by=published&limit=100"},
        ],
    }

    def handler(url, _h, _t):
        return FakeResponse(
            200,
            headers={"Content-Type": "application/json"},
            json_data={
                "items": [{"title": "item", "publishedAt": "2026-11-28T01:00:00+08:00", "links": {"original": "https://example.com/1"}}],
                "page": {"hasMore": True, "nextCursor": "same-cursor"},
            },
        )

    raw, _ = run_prefetch(whitelist, window, "2026-11-28", session=FakeSession(handler))
    src = raw["sources"][0]
    assert src["status"] == "partial"
    assert "duplicate cursor" in src["error"]


def test_html_extractor_filters_nav_anchors_and_isolates_sibling_dates():
    window = compute_daily_window("2026-11-28", "2026-11-28T07:06:14+08:00", prev_window_end=None)
    whitelist = {
        "frontier_models": [
            {"name": "Example Blog", "adapter": "html", "url": "https://example.com/news"},
        ],
        "team_cloud_agents": [],
        "super_personal_agents": [],
        "coding_agents": [],
        "infra_memory_ecosystem": [],
        "aggregators_hard_data": [],
    }
    html = (
        "<html><body>"
        + " ".join(["padding"] * 45)
        + "<details><a href='/news?spoken_language_code=ab'>Abkhazian</a></details>"
        + "<div>"
        + "<a href='/contact-sales'>Contact sales</a>"
        + "<a href='/news#start-a-call'>Start a call</a>"
        + "<a href='/news/first'>Nov 16, 2026 First real post</a>"
        + "<a href='/news/second'>Second post without own date</a>"
        + "<a href='/news/third'>Third post link</a>"
        + "</div>"
        + "<article><h2><a href='/news/fourth'>Fourth card title</a></h2>"
        + "<time datetime='2026-11-28T02:00:00Z'>Nov 28, 2026</time></article>"
        + "<article><h2><a href='/news/fifth'>Fifth card date only</a></h2>"
        + "<time datetime='2026-11-28'>Nov 28, 2026</time></article>"
        + "</body></html>"
    )

    raw, _ = run_prefetch(
        whitelist,
        window,
        "2026-11-28",
        session=FakeSession(lambda _u, _h, _t: FakeResponse(200, text=html)),
    )
    items = raw["sources"][0]["items"]
    urls = [item["url"] for item in items]
    assert "https://example.com/contact-sales" not in urls
    assert all("spoken_language_code=" not in u and "#" not in u for u in urls)
    by_url = {item["url"]: item for item in items}
    assert by_url["https://example.com/news/second"]["published_at"] is None
    assert by_url["https://example.com/news/fourth"]["precision"] == "exact"
    assert by_url["https://example.com/news/fourth"]["title"] == "Fourth card title"
    assert by_url["https://example.com/news/fifth"]["precision"] == "date_hint"
    assert by_url["https://example.com/news/fifth"]["published_at"] == "2026-11-28"


def test_atom_self_closing_link_malformed_aihot_and_hn_openrouter_failures():
    window = compute_daily_window("2026-11-28", "2026-11-28T07:06:14+08:00", prev_window_end=None)
    atom_xml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<feed xmlns="http://www.w3.org/2005/Atom">'
        '<entry><title>Atom Post</title>'
        '<link rel="alternate" href="https://example.com/atom-post"/>'
        '<published>2026-11-28T01:00:00Z</published>'
        '<summary>Body text</summary></entry></feed>'
    )
    whitelist = {
        "frontier_models": [{"name": "Simon", "adapter": "rss", "url": "https://example.com/atom.xml"}],
        "team_cloud_agents": [],
        "super_personal_agents": [],
        "coding_agents": [],
        "infra_memory_ecosystem": [],
        "aggregators_hard_data": [
            {"name": "AI HOT", "adapter": "aihot_api", "url": "https://aihot.virxact.com/api/v1/items?mode=all"},
            {"name": "HN", "adapter": "hn_api", "url": "https://hacker-news.firebaseio.com/v0/topstories.json"},
            {"name": "OpenRouter", "adapter": "openrouter_api", "url": "https://openrouter.ai/api/v1/models"},
        ],
    }

    def handler(url, _h, _t):
        if "atom.xml" in url:
            return FakeResponse(200, text=atom_xml)
        if "aihot.virxact.com" in url:
            return FakeResponse(200, headers={"Content-Type": "application/json"}, json_data=[])
        if "topstories.json" in url:
            return FakeResponse(200, headers={"Content-Type": "application/json"}, json_data=[101, 102])
        if "v0/item/" in url:
            return FakeResponse(429, text="rate limited")
        if "openrouter.ai" in url:
            return FakeResponse(200, headers={"Content-Type": "application/json"}, json_data={})
        raise AssertionError(f"unexpected {url}")

    raw, snapshot = run_prefetch(whitelist, window, "2026-11-28", session=FakeSession(handler))
    by_name = {s["name"]: s for s in raw["sources"]}
    assert by_name["Simon"]["status"] == "ok"
    assert by_name["Simon"]["items"][0]["url"] == "https://example.com/atom-post"
    assert by_name["AI HOT"]["status"] == "error"
    assert by_name["HN"]["status"] == "error"
    assert by_name["OpenRouter"]["status"] == "error"
    assert snapshot is None


def test_hn_overflow_timestamp_and_aihot_missing_cursor_and_openrouter_blank_id():
    window = compute_daily_window("2026-11-28", "2026-11-28T07:06:14+08:00", prev_window_end=None)
    whitelist = {
        "frontier_models": [],
        "team_cloud_agents": [],
        "super_personal_agents": [],
        "coding_agents": [],
        "infra_memory_ecosystem": [],
        "aggregators_hard_data": [
            {"name": "AI HOT", "adapter": "aihot_api", "url": "https://aihot.virxact.com/api/v1/items?mode=all"},
            {"name": "HN", "adapter": "hn_api", "url": "https://hacker-news.firebaseio.com/v0/topstories.json"},
            {"name": "OpenRouter", "adapter": "openrouter_api", "url": "https://openrouter.ai/api/v1/models"},
        ],
    }

    def handler(url, _h, _t):
        if "aihot.virxact.com" in url:
            return FakeResponse(
                200,
                headers={"Content-Type": "application/json"},
                json_data={"items": [], "page": {"hasMore": True}},
            )
        if "topstories.json" in url:
            return FakeResponse(200, headers={"Content-Type": "application/json"}, json_data=[999])
        if "v0/item/999.json" in url:
            return FakeResponse(
                200,
                headers={"Content-Type": "application/json"},
                json_data={"title": "Overflow timestamp story", "time": 10**20, "url": "https://example.com/hn"},
            )
        if "openrouter.ai" in url:
            return FakeResponse(
                200,
                headers={"Content-Type": "application/json"},
                json_data={"data": [{"id": "", "pricing": {"prompt": "0.000001", "completion": "0.000002"}}]},
            )
        raise AssertionError(f"unexpected {url}")

    raw, snapshot = run_prefetch(whitelist, window, "2026-11-28", session=FakeSession(handler))
    by_name = {s["name"]: s for s in raw["sources"]}
    assert by_name["AI HOT"]["status"] == "partial"
    assert by_name["HN"]["status"] == "ok"
    assert by_name["HN"]["items"][0]["published_at"] is None
    assert by_name["OpenRouter"]["status"] == "error"
    assert snapshot is None
