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

    # HTML and Markdown headings must match 100%
    html_headings = _extract_html_headings(html_text)
    md_headings = _extract_md_headings(md_text)
    assert html_headings == md_headings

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
