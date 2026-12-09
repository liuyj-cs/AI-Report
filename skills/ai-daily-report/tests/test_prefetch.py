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


def test_markdown_changelog_dust_multi_entry_and_perplexity_month_only():
    window = compute_daily_window("2026-11-28", "2026-11-28T09:00:00+08:00", prev_window_end=None)
    dust_md = (
        "> ## Documentation Index\n> Fetch https://docs.dust.tt/llms.txt\n\n# Changelog\n\n"
        "**November 27, 2026**\n\n## Sessions & Workspace\n\n### Session workspace tab redesign\n\nEqual dynamic widths.\n\n"
        "**November 26th, 2026**\n\n## Sessions & Workspace\n\n### Workspace quick switcher\n\nFast keyboard jump.\n\n"
        "**November 26th, 2026**\n\n## Edit Dust documents from external MCP clients\n\n"
        "External MCP clients can edit Dust docs with version history.\n\n"
        "**November 26th, 2026**\n\n## Detect paused agents in the Dust MCP server\n\n"
        "Added blockedActions field for human approval checkpoints.\n"
    )
    pplx_md = (
        "# Changelog\n\n**November 2026**\n\n**Perplexity API MCP Server: `perplexity_context` tool**\n\n"
        "Hosted MCP server now supports perplexity_context.\n"
    )
    whitelist = {
        "team_cloud_agents": [
            {
                "name": "Dust Changelog",
                "adapter": "markdown_changelog",
                "url": "https://docs.dust.tt/docs/changelog.md",
                "focus_note": "MCP 协同与阻塞审批",
                "fallback_query": "dust changelog {date}",
            },
            {
                "name": "Perplexity Changelog",
                "adapter": "markdown_changelog",
                "url": "https://docs.perplexity.ai/docs/resources/changelog.md",
                "fallback_query": "perplexity changelog {date}",
            },
        ],
    }

    def handler(url, _h, _t):
        if "dust.tt" in url:
            return FakeResponse(200, text=dust_md)
        if "perplexity.ai" in url:
            return FakeResponse(200, text=pplx_md)
        raise AssertionError(f"unexpected {url}")

    raw, _ = run_prefetch(whitelist, window, "2026-11-28", session=FakeSession(handler))
    by_name = {s["name"]: s for s in raw["sources"]}
    assert by_name["Dust Changelog"]["status"] == "ok"
    assert len(by_name["Dust Changelog"]["items"]) == 4
    assert all(it["url"] == "https://docs.dust.tt/docs/changelog" for it in by_name["Dust Changelog"]["items"])
    dates = [it["published_at"] for it in by_name["Dust Changelog"]["items"]]
    assert dates == ["2026-11-27", "2026-11-26", "2026-11-26", "2026-11-26"]
    assert "Sessions & Workspace: Workspace quick switcher" in [it["title"] for it in by_name["Dust Changelog"]["items"]]

    assert by_name["Perplexity Changelog"]["status"] == "month_only_needs_search"
    assert len(by_name["Perplexity Changelog"]["items"]) == 1

    digest = format_prefetch_digest(raw, whitelist, "2026-11-28")
    assert "Edit Dust documents from external MCP clients" in digest
    assert "Detect paused agents in the Dust MCP server" in digest
    assert "Perplexity Changelog" in digest and "month_only_needs_search" in digest


def test_github_releases_filters_auto_builds_and_undated_html_triggers_search():
    window = compute_daily_window("2026-11-29", "2026-11-29T08:30:00+08:00", prev_window_end="2026-11-28T15:00:00+08:00")
    whitelist = {
        "team_cloud_agents": [
            {
                "name": "Omnigent",
                "adapter": "github_releases",
                "repo": "omnigent-ai/omnigent",
                "focus_note": "Meta-Harness 多人协作",
                "fallback_query": "omnigent {date}",
            },
            {
                "name": "Static Nav Docs",
                "adapter": "html",
                "url": "https://example.com/docs",
                "fallback_query": "static docs {date}",
            },
        ],
        "aggregators_hard_data": [
            {
                "name": "GitHub Trending",
                "adapter": "html",
                "url": "https://github.com/trending",
                "allow_undated_html": True,
            }
        ],
    }
    nav_html = "<html><body>" + " ".join(["word"] * 50) + "<a href='/docs/enterprise'>Enterprise Setup Guide</a></body></html>"
    trending_html = (
        "<html><body>"
        + " ".join(["word"] * 50)
        + "<article><h2><a href='https://github.com/omnigent-ai/omnigent'>omnigent-ai / omnigent</a></h2></article>"
        + "<article><h2><a href='https://github.com/tobi/qmd'>tobi / qmd</a></h2></article>"
        + "</body></html>"
    )
    gh_releases = [
        {"tag_name": "v0.23.1.dev20261129", "name": "v0.23.1.dev20261129", "published_at": "2026-11-29T01:00:00Z", "body": "nightly"},
        {"tag_name": "canary.20261129", "name": "canary build", "published_at": "2026-11-29T00:30:00Z", "body": "canary"},
        {"tag_name": "dev-latest", "name": "dev-latest", "published_at": "2026-11-29T00:10:00Z", "body": "mutable"},
        {"tag_name": "v0.23.0-beta.1", "name": "v0.23.0-beta.1", "published_at": "2026-11-28T23:00:00Z", "body": "Omnibox cloud sandbox"},
    ]

    def handler(url, _h, _t):
        if "repos/omnigent-ai/omnigent/releases" in url:
            return FakeResponse(200, json_data=gh_releases)
        if "example.com/docs" in url:
            return FakeResponse(200, text=nav_html)
        if "github.com/trending" in url:
            return FakeResponse(200, text=trending_html)
        raise AssertionError(f"unexpected {url}")

    raw, _ = run_prefetch(whitelist, window, "2026-11-29", session=FakeSession(handler))
    by_name = {s["name"]: s for s in raw["sources"]}
    assert [it["title"] for it in by_name["Omnigent"]["items"]] == ["omnigent-ai/omnigent v0.23.0-beta.1"]
    assert by_name["Static Nav Docs"]["status"] == "undated_needs_search"
    assert by_name["GitHub Trending"]["status"] == "ok"

    recent_history = {
        "version": "2.0",
        "target_date": "2026-11-29",
        "scanned_dates": ["2026-11-20"],
        "missing_dates_7d": [],
        "unreadable_dates": [],
        "repos": {"tobi/qmd": {"slug": "tobi/qmd", "dates": ["2026-11-20"]}},
        "entries": [],
        "by_url": {},
        "by_dedup_key": {},
        "agent_product_days_7d": {},
    }
    digest = format_prefetch_digest(raw, whitelist, "2026-11-29", recent_history=recent_history)
    assert "v0.23.0-beta.1" in digest
    assert "v0.23.1.dev20261129" not in digest
    assert "Static Nav Docs" in digest and "undated_needs_search" in digest
    assert "[近30日工程栏未收录] [omnigent-ai / omnigent]" in digest
    assert "[近30日工程栏未收录] [tobi / qmd]" not in digest
    # Dynamic section numbering never skips numerals when hard_data_deltas is omitted
    assert "## 五、开放搜索词" in digest
    assert "## 六、近期已报道索引" in digest
    assert "## 七、近期已报道索引" not in digest


def test_hn_show_filter_and_openrouter_peak_canonicalization_and_long_rss_in_window():
    window = compute_daily_window("2026-11-29", "2026-11-29T08:30:00+08:00", prev_window_end="2026-11-28T15:00:00+08:00")
    # Build RSS where first 25 items are old, item #26 is inside window (verifies filter-before-cap)
    rss_items = [
        f"<item><title>Old {i}</title><link>https://example.com/old-{i}</link><pubDate>Mon, 01 Jun 2026 00:00:00 GMT</pubDate></item>"
        for i in range(25)
    ]
    rss_items.append(
        "<item><title>In-window item 26</title><link>https://example.com/in-win</link><pubDate>Sat, 28 Nov 2026 22:00:00 GMT</pubDate></item>"
    )
    rss_xml = "<rss version='2.0'><channel>" + "".join(rss_items) + "</channel></rss>"

    whitelist = {
        "frontier_models": [{"name": "Long RSS", "adapter": "rss", "url": "https://example.com/rss.xml"}],
        "aggregators_hard_data": [
            {"name": "Show HN", "adapter": "hn_show_api", "url": "https://hacker-news.firebaseio.com/v0/showstories.json"},
            {
                "name": "OpenRouter",
                "adapter": "openrouter_api",
                "url": "https://openrouter.ai/api/v1/models",
                "tracked_prefixes": ["openai/gpt-6", "minimax/minimax-m3"],
                "exclude_suffixes": [":batch", ":free"],
            },
        ],
    }

    show_stories = {
        1: {"title": "Show HN: Sourdough bread timer", "time": 1795900000, "url": "https://bread.example"},
        2: {"title": "Show HN: Wood carving jig", "time": 1795900100, "url": "https://wood.example"},
        3: {"title": "Show HN: Pippin encrypted AI agent bridge", "time": 1795903200, "url": "https://pippin.chat"},
    }
    or_payload = {
        "data": [
            {
                "id": "openai/gpt-6.2-astra",
                "pricing": {
                    "prompt": "0.000008",
                    "completion": "0.00004",
                    "input_cache_read": "0.0000004",
                    "input_cache_write": "0.00001",
                    "overrides": [{"min_prompt_tokens": 272000, "prompt": "0.000016", "completion": "0.00006"}],
                },
            },
            {"id": "openai/gpt-6.2-astra:batch", "pricing": {"prompt": "0.000004", "completion": "0.00002"}},
            {"id": "openai/gpt-oss-20b", "pricing": {"prompt": "0.00000005", "completion": "0.0000002"}},
            {
                "id": "minimax/minimax-m3.1-flash",
                "pricing": {
                    "prompt": "0.000000075",
                    "completion": "0.0000003",
                    "input_cache_read": "0",
                    "overrides": [
                        {"utc_start": 1500, "utc_end": 100, "prompt": "0.000000075", "completion": "0.0000003"},
                        {"utc_start": 100, "utc_end": 1500, "prompt": "0.00000015", "completion": "0.0000006"},
                    ],
                },
            },
        ]
    }

    def handler(url, _h, _t):
        if "rss.xml" in url:
            return FakeResponse(200, text=rss_xml)
        if "showstories.json" in url:
            return FakeResponse(200, headers={"Content-Type": "application/json"}, json_data=[1, 2, 3])
        if "v0/item/" in url:
            sid = int(url.rsplit("/", 1)[-1].split(".")[0])
            return FakeResponse(200, headers={"Content-Type": "application/json"}, json_data=show_stories[sid])
        if "openrouter.ai" in url:
            return FakeResponse(200, headers={"Content-Type": "application/json"}, json_data=or_payload)
        raise AssertionError(f"unexpected {url}")

    raw, snapshot = run_prefetch(whitelist, window, "2026-11-29", session=FakeSession(handler))
    by_name = {s["name"]: s for s in raw["sources"]}
    assert by_name["Show HN"]["status"] == "ok"
    assert len(by_name["Show HN"]["items"]) == 1
    assert "Pippin" in by_name["Show HN"]["items"][0]["title"]

    models = {m["model"]: m for m in snapshot["sources"]["openrouter"]["models"]}
    assert set(models.keys()) == {"openai/gpt-6.2-astra", "minimax/minimax-m3.1-flash"}
    # Long-context override ignored; cache read/write captured
    assert models["openai/gpt-6.2-astra"]["input_price_per_mtok"] == 8.0
    assert models["openai/gpt-6.2-astra"]["cache_read_price_per_mtok"] == 0.4
    assert "pricing_basis" not in models["openai/gpt-6.2-astra"]
    # Off-peak time override normalized to standard peak 0.15/0.60 and zero cache_read preserved
    assert models["minimax/minimax-m3.1-flash"]["input_price_per_mtok"] == 0.15
    assert models["minimax/minimax-m3.1-flash"]["output_price_per_mtok"] == 0.6
    assert models["minimax/minimax-m3.1-flash"]["cache_read_price_per_mtok"] == 0.0
    assert models["minimax/minimax-m3.1-flash"]["pricing_basis"] == "standard_peak"

    digest = format_prefetch_digest(raw, whitelist, "2026-11-29")
    assert "In-window item 26" in digest
    assert "Old 0" not in digest


def test_aihot_preserves_provenance_deprioritizes_tips_and_separates_aggregators():
    window = compute_daily_window("2026-12-08", "2026-12-08T07:05:00+08:00", prev_window_end="2026-12-07T07:01:35+08:00")
    whitelist = {
        "team_cloud_agents": [
            {"name": "Kortix", "adapter": "github_releases", "repo": "kortix-ai/CompanyOS"},
        ],
        "aggregators_hard_data": [
            {"name": "AI HOT", "adapter": "aihot_api", "url": "https://aihot.virxact.com/api/v1/items?mode=all"},
            {"name": "HN", "adapter": "hn_api", "url": "https://hacker-news.firebaseio.com/v0/topstories.json"},
        ],
    }

    aihot_items = [
        {
            "title": "Anthropic 推出 Claude Duet：会主动发消息的智能体助手",
            "originalTitle": "Advent of Claude 2026 - Day 7 - Claude - Duet",
            "summary": "Ado Kukic 介绍 Claude Duet 研究预览。",
            "source": {"name": "X：Ado Kukic（Anthropic 开发者关系） (@adocomplete)"},
            "category": "ai-products",
            "score": 52,
            "publishedAt": "2026-12-07T20:49:50.000Z",
            "discoveredAt": "2026-12-07T20:55:00.000Z",
            "links": {"original": "https://x.com/adocomplete/status/2130042118613967068"},
        },
        {
            "title": "某个提示词技巧帖",
            "originalTitle": "Use this prompt trick every day",
            "summary": "技巧汇总。",
            "source": {"name": "X：Someone (@tipster)"},
            "category": "tip",
            "score": 90,
            "publishedAt": "2026-12-07T22:00:00.000Z",
            "links": {"original": "https://x.com/tipster/status/1"},
        },
    ]
    # Add 59 more core items + 5 more tips so total=66 (>60 cap): all 60 core items must win over tips
    for idx in range(59):
        aihot_items.append(
            {
                "title": f"核心发布 #{idx}",
                "summary": "正式发布",
                "source": {"name": "Official"},
                "category": "ai-models",
                "publishedAt": f"2026-12-07T10:{idx:02d}:00.000Z",
                "links": {"original": f"https://example.com/core-{idx}"},
            }
        )
    for idx in range(5):
        aihot_items.append(
            {
                "title": f"多余观点帖 #{idx}",
                "summary": "观点",
                "source": {"name": "Opinion"},
                "category": "opinion",
                "publishedAt": f"2026-12-07T22:1{idx}:00.000Z",
                "links": {"original": f"https://example.com/opinion-{idx}"},
            }
        )

    def handler(url, _h, _t):
        if "repos/kortix-ai/CompanyOS/releases" in url:
            return FakeResponse(
                200,
                json_data=[
                    {
                        "tag_name": "v0.18.2",
                        "name": "v0.18.2",
                        "published_at": "2026-12-07T19:49:21Z",
                        "html_url": "https://github.com/kortix-ai/CompanyOS/releases/tag/v0.18.2",
                        "body": "API approvals",
                    }
                ],
            )
        if "aihot.virxact.com" in url:
            return FakeResponse(200, headers={"Content-Type": "application/json"}, json_data={"items": aihot_items, "page": {"hasMore": False}})
        if "topstories.json" in url:
            return FakeResponse(200, headers={"Content-Type": "application/json"}, json_data=[42])
        if "v0/item/42.json" in url:
            return FakeResponse(
                200,
                headers={"Content-Type": "application/json"},
                json_data={"title": "Old blog post trending on HN", "time": 1796670000, "url": "https://blog.example/old"},
            )
        raise AssertionError(f"unexpected {url}")

    raw, _ = run_prefetch(whitelist, window, "2026-12-08", session=FakeSession(handler))
    by_name = {s["name"]: s for s in raw["sources"]}
    duet_raw = by_name["AI HOT"]["items"][0]
    assert duet_raw["original_title"] == "Advent of Claude 2026 - Day 7 - Claude - Duet"
    assert duet_raw["source_name"] == "X：Ado Kukic（Anthropic 开发者关系） (@adocomplete)"
    assert duet_raw["category"] == "ai-products"
    assert duet_raw["score"] == 52
    assert duet_raw["time_basis"] == "post_time"
    assert duet_raw["discovered_at"] == "2026-12-08T04:55:00+08:00"
    assert len(by_name["AI HOT"]["items"]) == 66  # raw retains everything

    digest = format_prefetch_digest(raw, whitelist, "2026-12-08")
    sec1_pos = digest.index("## 一、直连官方源窗口内命中")
    sec2_pos = digest.index("## 二、聚合与社区线索")
    kortix_pos = digest.index("kortix-ai/CompanyOS v0.18.2")
    duet_pos = digest.index("Advent of Claude 2026 - Day 7 - Claude - Duet")
    hn_pos = digest.index("Old blog post trending on HN")
    assert sec1_pos < kortix_pos < sec2_pos < duet_pos < hn_pos
    assert "[ai-products] [X：Ado Kukic（Anthropic 开发者关系） (@adocomplete)]" in digest
    assert "(post_time score=52)" in digest
    assert "(hn_submit)" in digest
    # All 60 core items occupy the 60-item AI HOT cap; tips/opinions do not crowd out core items
    assert "核心发布 #58" in digest
    assert "某个提示词技巧帖" not in digest
    assert "已省略其余 0 条主类线索与 6 条 tip/opinion 线索" in digest


def test_non_publication_time_basis_warnings_across_adapters():
    window = compute_daily_window("2026-12-08", "2026-12-08T07:05:00+08:00", prev_window_end="2026-12-07T07:01:35+08:00")
    atom_xml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<feed xmlns="http://www.w3.org/2005/Atom">'
        '<entry><title>Edited Old Post</title>'
        '<link rel="alternate" href="https://example.com/edited"/>'
        '<updated>2026-12-07T18:00:00Z</updated>'
        '<summary>Fixed typo</summary></entry></feed>'
    )
    whitelist = {
        "frontier_models": [
            {"name": "Atom Updated Feed", "adapter": "rss", "url": "https://example.com/atom.xml"},
            {"name": "Org Push Feed", "adapter": "github_org", "org": "example-org"},
            {"name": "HF Modified Feed", "adapter": "hf_org", "org": "example-hf"},
        ],
        "team_cloud_agents": [
            {"name": "CreatedOnly Release", "adapter": "github_releases", "repo": "org/rel"},
        ],
    }

    def handler(url, _h, _t):
        if "atom.xml" in url:
            return FakeResponse(200, text=atom_xml)
        if "orgs/example-org/repos" in url:
            return FakeResponse(
                200,
                json_data=[{"full_name": "example-org/repo", "html_url": "https://github.com/example-org/repo", "pushed_at": "2026-12-07T19:00:00Z", "description": "README tweak"}],
            )
        if "huggingface.co/api/models" in url:
            return FakeResponse(
                200,
                json_data=[{"id": "example-hf/old-model", "lastModified": "2026-12-07T19:30:00Z", "tags": ["text"]}],
            )
        if "repos/org/rel/releases" in url:
            return FakeResponse(
                200,
                json_data=[{"tag_name": "v1.0", "name": "v1.0", "created_at": "2026-12-07T20:00:00Z", "html_url": "https://github.com/org/rel/releases/tag/v1.0", "body": "draft"}],
            )
        raise AssertionError(f"unexpected {url}")

    raw, _ = run_prefetch(whitelist, window, "2026-12-08", session=FakeSession(handler))
    by_name = {s["name"]: s for s in raw["sources"]}
    assert by_name["Atom Updated Feed"]["items"][0]["time_basis"] == "atom_updated"
    assert by_name["Org Push Feed"]["items"][0]["time_basis"] == "repo_pushed"
    assert by_name["HF Modified Feed"]["items"][0]["time_basis"] == "model_modified"
    assert by_name["CreatedOnly Release"]["items"][0]["time_basis"] == "release_created"

    digest = format_prefetch_digest(raw, whitelist, "2026-12-08")
    assert "⚠️atom_updated" in digest
    assert "⚠️repo_pushed" in digest
    assert "⚠️model_modified" in digest
    assert "⚠️release_created" in digest


def test_shared_changelog_url_badge_shows_prior_title_and_interview_21d_horizon():
    window = compute_daily_window("2026-12-09", "2026-12-09T07:05:00+08:00", prev_window_end="2026-12-08T07:01:30+08:00")
    dust_md = "# Changelog\n\n**December 9, 2026**\n\n## New approvals\n\nNew controls.\n"
    whitelist = {
        "team_cloud_agents": [
            {"name": "Dust Changelog", "adapter": "markdown_changelog", "url": "https://docs.dust.tt/docs/changelog.md"},
        ],
        "aggregators_hard_data": [
            {"name": "AI HOT", "adapter": "aihot_api", "url": "https://aihot.virxact.com/api/v1/items?mode=all"},
        ],
    }

    def handler(url, _h, _t):
        if "dust.tt" in url:
            return FakeResponse(200, text=dust_md)
        if "aihot.virxact.com" in url:
            return FakeResponse(
                200,
                headers={"Content-Type": "application/json"},
                json_data={
                    "items": [
                        {
                            "title": "旧访谈转发",
                            "summary": "18天前的访谈",
                            "publishedAt": "2026-12-08T20:00:00Z",
                            "links": {"original": "https://x.com/host/status/555?s=20&t=xyz"},
                        }
                    ],
                    "page": {"hasMore": False},
                },
            )
        raise AssertionError(f"unexpected {url}")

    raw, _ = run_prefetch(whitelist, window, "2026-12-09", session=FakeSession(handler))
    recent_history = {
        "version": "2.0",
        "target_date": "2026-12-09",
        "scanned_dates": ["2026-11-21", "2026-12-08"],
        "missing_dates_7d": [],
        "unreadable_dates": [],
        "repos": {},
        "entries": [
            {"date": "2026-12-08", "days_ago": 1, "section": "watchlist", "is_watchlist": True, "title": "CSV 导出"},
            {"date": "2026-11-21", "days_ago": 18, "section": "interviews", "is_watchlist": False, "title": "老访谈"},
        ],
        "by_url": {
            "https://docs.dust.tt/docs/changelog": [
                {"date": "2026-12-08", "days_ago": 1, "section": "watchlist", "is_watchlist": True, "title": "CSV 导出"}
            ],
            "https://x.com/host/status/555": [
                {"date": "2026-11-21", "days_ago": 18, "section": "interviews", "is_watchlist": False, "title": "老访谈"}
            ],
        },
        "by_dedup_key": {},
        "agent_product_days_7d": {},
    }
    digest = format_prefetch_digest(raw, whitelist, "2026-12-09", recent_history=recent_history)
    assert "[同链曾引:2026-12-08 观察 CSV 导出]" in digest
    assert "[同链曾引:2026-11-21 老访谈]" in digest
