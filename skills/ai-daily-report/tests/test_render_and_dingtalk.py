import json
import re

from bs4 import BeautifulSoup
import pytest

from render import render_bundle
from time_window import compute_daily_window
from validate_dingtalk import validate_heading_outline, validate_readback_text


def _complex_daily():
    window = compute_daily_window("2026-11-28", "2026-11-28T07:06:14+08:00", prev_window_end=None)
    return {
        "version": "2.0",
        "type": "daily",
        "date": "2026-11-28",
        "window": window,
        "generated_at": "2026-11-28T07:10:00+08:00",
        "coverage_note": "覆盖核心模型源、团队协作源与开源生态。",
        "highlights": [
            {"point": "Kortix 强化无人值守安全门", "detail": "支持共享卷、C/C++ 沙箱编译与定时任务默认暂停。", "ref_url": "https://kortix.com/changelog/releases"}
        ],
        "models": {
            "items": [
                {
                    "title": "d1.3-ultra 决策模型",
                    "vendor": "Liquid AI",
                    "region": "US",
                    "tier": "major",
                    "release_stage": "ga",
                    "published_at": "2026-11-28T02:25:00+08:00",
                    "published_at_confidence": "exact",
                    "summary": "延迟 < 5 ms 时仍保持高校准度。",
                    "takeaway": "文档固定选项决策成本低，工具调用仍弱于 Bison。",
                    "source_name": "Artificial Analysis",
                    "source_url": "https://artificialanalysis.ai/decision-models/d1-3-ultra",
                    "dedup_key": "liquid-d13",
                    "benchmarks": {
                        "conditions": "AA v2.1 同一端点评测",
                        "pricing": "输入 $0.042/Mtok",
                        "rows": [
                            {"metric": "AA Decision Index", "what_it_tests": "综合决策校准", "score": 76.43, "unit": "分", "comparators": "Bison 31B: 75.88 分", "note": "延迟 < 5 ms"},
                            {"metric": "AA-Paperclip", "what_it_tests": "文档定项提取", "score": 77.23, "unit": "分", "comparators": "Bison 31B: 73.33 分", "note": "C/C++ 文档同样适用"},
                        ],
                    },
                }
            ],
            "market_deltas": [
                {
                    "kind": "snapshot",
                    "source": "openrouter",
                    "subject": "liquid/d1.3-ultra",
                    "metric": "input_price_per_mtok",
                    "unit": "USD/Mtok",
                    "curr_date": "2026-11-28",
                    "new_value": 0.042,
                }
            ],
        },
        "agents": {
            "tracks": {
                "team_cloud": [
                    {
                        "title": "Kortix v0.16.6 上线共享云盘",
                        "product": "Kortix",
                        "release_stage": "ga",
                        "importance": "core",
                        "published_at": "2026-11-27T20:00:00+08:00",
                        "published_at_confidence": "exact",
                        "summary": "共享卷云盘与 My Kortix 前置授权确认。",
                        "takeaway": "团队定时任务应先试跑再激活。",
                        "source_name": "Kortix",
                        "source_url": "https://kortix.com/changelog/releases",
                        "dedup_key": "kortix-0166",
                    }
                ],
                "super_agent": [],
                "personal_agent": [],
                "coding_agent": [],
            }
        },
        "infra_practice": {
            "items": [
                {
                    "title": "QMD 混合检索与 Git 真相源",
                    "category": "memory_context",
                    "summary": "零外部 LLM 开销实现本地 Markdown 混合检索。",
                    "takeaway": "适合团队知识库 Layer 2 检索。",
                    "source_name": "GitHub",
                    "source_url": "https://github.com/tobi/qmd",
                    "dedup_key": "tobi-qmd",
                    "repo_slug": "tobi/qmd",
                    "stats_note": "31.2k stars",
                }
            ]
        },
        "signals_takeaways": {
            "policy_security": [],
            "interviews": [],
            "actions": [
                {"title": "试点定时任务试跑门", "kind": "adopt_idea", "detail": "给云端定时任务加一次试跑成功门槛。", "related_titles": ["Kortix v0.16.6 上线共享云盘"]}
            ],
        },
    }


def _extract_html_headings(html_text):
    soup = BeautifulSoup(html_text, "html.parser")
    container = soup.select_one(".container")
    for node in container.select("nav, footer"):
        node.decompose()
    return [(int(n.name[1]), " ".join(n.get_text().split())) for n in container.find_all(re.compile(r"^h[1-6]$"))]


def _extract_md_headings(md_text):
    out = []
    for line in md_text.splitlines():
        m = re.match(r"^(#{1,6})\s+(.+)$", line.strip())
        if m:
            out.append((len(m.group(1)), " ".join(m.group(2).split())))
    return out


def test_complex_render_html_md_outline_and_dingtalk_strict_validation(tmp_path):
    report = _complex_daily()
    html_path, md_path = render_bundle(report, output_dir=tmp_path, stem="daily")
    html_text = html_path.read_text(encoding="utf-8")
    md_text = md_path.read_text(encoding="utf-8")

    # HTML and Markdown headings must match 100%, with Agent section rendered ahead of Models
    html_headings = _extract_html_headings(html_text)
    md_headings = _extract_md_headings(md_text)
    assert html_headings == md_headings
    assert (2, "今日要点") in md_headings
    assert "今日核心判断" not in html_text and "今日核心判断" not in md_text
    assert md_text.index("## 一、Agent 产品演进") < md_text.index("## 二、模型与算力定价")
    assert html_text.index("一、Agent 产品演进") < html_text.index("二、模型与算力定价")

    # Continuous GFM table (1 header + 1 separator + 2 data rows = 4 lines, never split)
    table_lines = [line for line in md_text.splitlines() if line.startswith("|")]
    assert len(table_lines) == 4
    assert "table-wrap" in html_text
    assert "76.43 分" in html_text and "76.43 分" in md_text
    assert "C/C++" in md_text

    blocks_payload = {
        "success": True,
        "hasMore": False,
        "blocks": [
            {"blockType": "heading", "element": {"heading": {"level": f"heading-{lvl}", "text": txt}}}
            for lvl, txt in html_headings
        ],
    }
    validate_heading_outline(html_path, blocks_payload)
    validate_readback_text(md_path, {"success": True, "markdown": md_text})

    # Flipping comparison operator (< -> >) MUST fail validation!
    flipped = md_text.replace("延迟 < 5 ms", "延迟 > 5 ms")
    with pytest.raises(ValueError, match="differs"):
        validate_readback_text(md_path, {"success": True, "markdown": flipped})

    # Shifting table column boundary MUST fail validation!
    shifted = md_text.replace("| AA Decision Index | 综合决策校准 |", "| AA Decision | Index 综合决策校准 |")
    with pytest.raises(ValueError, match="table structure"):
        validate_readback_text(md_path, {"success": True, "markdown": shifted})


def test_dingtalk_preserves_literal_asterisk_and_renders_omitted_change_pct_and_weekly_separator(tmp_path):
    report = _complex_daily()
    report["models"]["market_deltas"].append(
        {
            "kind": "delta",
            "source": "openrouter",
            "subject": "A* search helper",
            "metric": "input_price_per_mtok",
            "unit": "USD/Mtok",
            "prev_date": "2026-11-27",
            "curr_date": "2026-11-28",
            "old_value": 1.0,
            "new_value": 2.0,
            "delta": 1.0,
        }
    )
    html_path, md_path = render_bundle(report, output_dir=tmp_path, stem="delta")
    md_text = md_path.read_text(encoding="utf-8")
    assert "A* search helper" in md_text
    # Dropping literal '*' in A* search or inside `a**b**c` must fail DingTalk verification
    degraded = md_text.replace("A* search helper", "A search helper").replace("**", "")
    with pytest.raises(ValueError, match="differs from final Markdown"):
        validate_readback_text(md_path, {"success": True, "markdown": degraded})
    code_md = tmp_path / "code.md"
    code_md.write_text("# 标题\n\n表达式 `a**b**c` 与 **粗体**\n", encoding="utf-8")
    validate_readback_text(code_md, {"success": True, "markdown": "# 标题\n\n表达式 `a**b**c` 与 粗体\n"})
    with pytest.raises(ValueError, match="differs from final Markdown"):
        validate_readback_text(code_md, {"success": True, "markdown": "# 标题\n\n表达式 `abc` 与 粗体\n"})
    validate_readback_text(md_path, {"success": True, "markdown": md_text.replace("**d1.3-ultra**", "d1.3-ultra")})

    # Weekly Markdown must keep a blank line before '---' after {% endfor %} on model sources
    weekly = {
        "version": "2.0",
        "type": "weekly",
        "week_start": "2026-11-22",
        "week_end": "2026-11-28",
        "generated_at": "2026-11-28T08:00:00+08:00",
        "source_days": {"used": ["2026-11-28"], "fallback_md": [], "missing": ["2026-11-22", "2026-11-23", "2026-11-24", "2026-11-25", "2026-11-26", "2026-11-27"]},
        "coverage_note": "覆盖",
        "weekly_themes": [{"theme": "T", "synthesis": "S", "key_events": ["E"]}],
        "models_update": [{"tier_label": "旗舰", "headline": "H", "changes": "C", "routing_implication": "R", "sources": [{"title": "Primary", "url": "https://example.test/", "date": "2026-11-28"}]}],
        "agent_tracks": {k: {"headline_trend": "", "updates": []} for k in ("team_cloud", "super_agent", "personal_agent", "coding_agent", "infra_practice")},
        "deep_reads": [],
        "next_week_focus": {"risks": [], "next_actions": []},
    }
    _, wmd_path = render_bundle(weekly, output_dir=tmp_path, stem="weekly")
    wmd = wmd_path.read_text(encoding="utf-8")
    assert "来源：[2026-11-28 Primary](https://example.test/)\n\n---" in wmd


def test_sparse_daily_hides_empty_sections_and_renumbers_cleanly(tmp_path):
    report = _complex_daily()
    report["models"] = {"items": [], "market_deltas": []}
    report["infra_practice"] = {"items": []}
    report["signals_takeaways"] = {"policy_security": [], "interviews": [], "actions": []}

    html_path, md_path = render_bundle(report, output_dir=tmp_path, stem="sparse")
    html_text = html_path.read_text(encoding="utf-8")
    md_text = md_path.read_text(encoding="utf-8")

    # Only agents section remains -> automatically numbered "一、Agent 产品演进"
    assert "一、Agent 产品演进" in html_text
    assert "一、Agent 产品演进" in md_text
    assert "模型与算力定价" not in html_text
    assert "Super Agent" not in html_text
    assert _extract_html_headings(html_text) == _extract_md_headings(md_text)


def test_weekly_render_html_md_outline_and_dingtalk_strict_validation(tmp_path):
    weekly = {
        "version": "2.0",
        "type": "weekly",
        "week_start": "2026-11-22",
        "week_end": "2026-11-28",
        "generated_at": "2026-11-29T08:25:00+08:00",
        "source_days": {
            "used": ["2026-11-28"],
            "fallback_md": [],
            "missing": ["2026-11-22", "2026-11-23", "2026-11-24", "2026-11-25", "2026-11-26", "2026-11-27"],
        },
        "coverage_note": "覆盖 1 日本地日报与 6 日周级补查。",
        "weekly_themes": [
            {"theme": "自研推理芯片进入公开基准", "synthesis": "延迟 < 10 ms 且性价比提升。", "key_events": ["Trainium3 登榜"]}
        ],
        "models_update": [
            {
                "tier_label": "算力底座",
                "headline": "Trainium3 AgentX 实测",
                "changes": "744B FP4 性价比领先 2.28 倍。",
                "routing_implication": "多云采购纳入压测。",
                "sources": [{"title": "SemiAnalysis", "url": "https://example.test/t3", "date": "2026-11-27"}],
            }
        ],
        "agent_tracks": {
            "team_cloud": {
                "headline_trend": "后台常驻自动化加速。",
                "updates": [
                    {
                        "product": "Dust",
                        "what_happened": "支持 blockedActions 暂停检测。",
                        "takeaway": "显式暴露人工审批阻塞态。",
                        "url": "https://example.test/dust",
                        "date": "2026-11-26",
                    }
                ],
            },
            "super_agent": {"headline_trend": "", "updates": []},
            "personal_agent": {"headline_trend": "", "updates": []},
            "coding_agent": {"headline_trend": "", "updates": []},
            "infra_practice": {"headline_trend": "", "updates": []},
        },
        "deep_reads": [
            {
                "title": "Messages API 迁至 Rust",
                "source_name": "Anthropic",
                "url": "https://example.test/rust",
                "summary": "影子流量验证零停机迁移，CPU 降 70%。",
                "engineering_takeaway": "先搭验证闭环再大规模重构。",
                "applicability": "adopt_now",
            }
        ],
        "next_week_focus": {
            "risks": [
                {
                    "title": "第三方 Skill 外发风险",
                    "impact": "默认远端上报可能泄露源码。",
                    "url": "https://example.test/risk",
                    "date": "2026-11-28",
                }
            ],
            "next_actions": [
                {"title": "审计外部 Skill", "kind": "guard", "detail": "排查隐式外域上报并收紧出站白名单。"}
            ],
        },
    }
    html_path, md_path = render_bundle(weekly, output_dir=tmp_path, stem="weekly-full")
    html_text = html_path.read_text(encoding="utf-8")
    md_text = md_path.read_text(encoding="utf-8")

    html_headings = _extract_html_headings(html_text)
    md_headings = _extract_md_headings(md_text)
    assert html_headings == md_headings
    assert md_text.index("纳入日报：2026-11-28") < md_text.index("## 一、本周核心趋势主线")
    assert md_text.count("纳入日报：") == 1
    assert html_text.count("纳入日报：") == 1
    assert md_text.index("## 二、Agent 赛道与底座周度演进") < md_text.index("## 三、本周产品深拆与工程借鉴") < md_text.index("## 四、模型格局与路由坐标更新")
    assert 'href="#sec-deep_reads"' in html_text and 'id="sec-deep_reads"' in html_text

    blocks_payload = {
        "success": True,
        "hasMore": False,
        "blocks": [
            {"blockType": "heading", "element": {"heading": {"level": f"heading-{lvl}", "text": txt}}}
            for lvl, txt in html_headings
        ],
    }
    validate_heading_outline(html_path, blocks_payload)
    validate_readback_text(md_path, {"success": True, "markdown": md_text})

    with pytest.raises(ValueError, match="differs"):
        validate_readback_text(md_path, {"success": True, "markdown": md_text.replace("延迟 < 10 ms", "延迟 > 10 ms")})

    # Dropping upfront source_days line or moving it back to the footer MUST fail DingTalk readback check
    missing_cov = "\n".join(ln for ln in md_text.splitlines() if not ln.startswith("纳入日报："))
    with pytest.raises(ValueError, match="differs"):
        validate_readback_text(md_path, {"success": True, "markdown": missing_cov})


def test_mobile_email_template_structure_guards(tmp_path):
    daily_html_path, _ = render_bundle(_complex_daily(), output_dir=tmp_path, stem="daily-mobile")
    weekly = {
        "version": "2.0",
        "type": "weekly",
        "week_start": "2026-11-22",
        "week_end": "2026-11-28",
        "generated_at": "2026-11-29T08:25:00+08:00",
        "source_days": {"used": ["2026-11-28"], "fallback_md": [], "missing": []},
        "coverage_note": "覆盖",
        "weekly_themes": [{"theme": "T", "synthesis": "S", "key_events": ["E"]}],
        "models_update": [],
        "agent_tracks": {k: {"headline_trend": "", "updates": []} for k in ("team_cloud", "super_agent", "personal_agent", "coding_agent", "infra_practice")},
        "deep_reads": [],
        "next_week_focus": {"risks": [], "next_actions": []},
    }
    weekly_html_path, _ = render_bundle(weekly, output_dir=tmp_path, stem="weekly-mobile")

    for path in (daily_html_path, weekly_html_path):
        html_text = path.read_text(encoding="utf-8")
        soup = BeautifulSoup(html_text, "html.parser")
        assert soup.find("meta", attrs={"name": "x-apple-disable-message-reformatting"}) is not None
        style = soup.find("style").get_text()
        assert "-webkit-text-size-adjust: 100%" in style
        assert "word-wrap: break-word" in style
        assert "overflow-wrap: anywhere" in style
        # Root body must not carry horizontal padding (Apple Mail reformatting double-deducts it); padding belongs on .container.
        body_block = re.search(r"(?:^|\n)\s*body\s*\{([^}]*)\}", style)
        assert body_block is not None and "padding" not in body_block.group(1)
        assert re.search(r"html,\s*body\s*\{[^}]*padding:\s*0\s*;", style, re.S) is not None
        assert re.search(r"\.container\s*\{[^}]*padding:\s*18px\s+16px\s+40px\s*;", style, re.S) is not None

    daily_soup = BeautifulSoup(daily_html_path.read_text(encoding="utf-8"), "html.parser")
    daily_style = daily_soup.find("style").get_text()
    table_block = re.search(r"(?:^|\n)\s*table\s*\{([^}]*)\}", daily_style)
    assert table_block is not None
    assert "min-width" not in table_block.group(1)
    assert "table-layout: fixed" in table_block.group(1)
    assert "::before" not in daily_style
    assert ":nth-child(" not in daily_style
    assert re.search(r"\.cell-label\s*\{[^}]*display:\s*none\s*;", daily_style, re.S) is not None
    assert re.search(r"@media\s*\(max-width:\s*560px\)\s*\{.*?\.(?:bench-table\s+)?\.?cell-label\s*\{[^}]*display:\s*inline\s*;", daily_style, re.S) is not None
    assert re.search(r"th,\s*td\s*\{[^}]*word-wrap:\s*break-word\s*;", daily_style, re.S) is not None

    bench_tables = daily_soup.select("table.bench-table")
    assert len(bench_tables) == 1
    expected_labels = ["评测项目：", "测什么：", "本模型：", "关键对照：", "备注："]
    for table in bench_tables:
        rows = table.select("tbody tr")
        assert len(rows) == 2
        for row in rows:
            labels = [span.get_text() for span in row.select("td > span.cell-label")]
            assert labels == expected_labels


def test_daily_optional_takeaway_omits_empty_labels_cleanly(tmp_path):
    report = _complex_daily()
    # Omit takeaway on agents, set empty string on models, whitespace-only on infra_practice
    report["agents"]["tracks"]["team_cloud"][0].pop("takeaway")
    report["models"]["items"][0]["takeaway"] = ""
    report["infra_practice"]["items"][0]["takeaway"] = "   "

    html_path, md_path = render_bundle(report, output_dir=tmp_path, stem="no-takeaway")
    html_text = html_path.read_text(encoding="utf-8")
    md_text = md_path.read_text(encoding="utf-8")

    assert 'class="takeaway"' not in html_text
    for label in ("启示：", "判断：", "启发："):
        assert label not in html_text
        assert label not in md_text
    assert "\n\n\n" not in md_text

    html_headings = _extract_html_headings(html_text)
    assert html_headings == _extract_md_headings(md_text)
    blocks_payload = {
        "success": True,
        "hasMore": False,
        "blocks": [
            {"blockType": "heading", "element": {"heading": {"level": f"heading-{lvl}", "text": txt}}}
            for lvl, txt in html_headings
        ],
    }
    validate_heading_outline(html_path, blocks_payload)
    validate_readback_text(md_path, {"success": True, "markdown": md_text})

    # Stale heading title in DingTalk readback must fail outline verification
    stale_blocks = json.loads(json.dumps(blocks_payload))
    for blk in stale_blocks["blocks"]:
        if blk["element"]["heading"]["text"] == "今日要点":
            blk["element"]["heading"]["text"] = "今日核心判断"
    with pytest.raises(ValueError, match="heading outline differs"):
        validate_heading_outline(html_path, stale_blocks)

    # Mixed cards: cards with non-empty takeaway render trimmed text, cards without omit it
    report["models"]["items"][0]["takeaway"] = "  只保留具体成本与选型结论。  "
    html_mixed, md_mixed = render_bundle(report, output_dir=tmp_path, stem="mixed-takeaway")
    html_mixed_text = html_mixed.read_text(encoding="utf-8")
    md_mixed_text = md_mixed.read_text(encoding="utf-8")
    assert '<p class="takeaway">判断：只保留具体成本与选型结论。</p>' in html_mixed_text
    assert "**判断：** 只保留具体成本与选型结论。" in md_mixed_text
    assert "启示：" not in html_mixed_text and "启发：" not in html_mixed_text

    # Dropping a present takeaway line from DingTalk readback must fail full-text verification
    dropped_takeaway_md = md_mixed_text.replace("**判断：** 只保留具体成本与选型结论。\n\n", "")
    with pytest.raises(ValueError, match="differs from final Markdown"):
        validate_readback_text(md_mixed, {"success": True, "markdown": dropped_takeaway_md})
