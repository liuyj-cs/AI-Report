#!/usr/bin/env python3
"""Native dual-format (HTML + Markdown) renderer for AIReport v2.0."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape

SKILL_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = SKILL_ROOT / "templates"

CN_NUMBERS = ["一", "二", "三", "四", "五", "六"]

STAGE_LABELS = {
    "ga": "正式可用",
    "beta": "公测",
    "preview": "预览",
    "announced": "已发布",
    "open_weights": "开放权重",
    "open_source": "开源",
    "pricing": "调价",
}

REGION_LABELS = {"US": "海外", "CN": "国内", "Other": "其他"}
IMPORTANCE_LABELS = {"core": "核心", "watch": "观察"}

TRACK_META = [
    ("team_cloud", "团队协作与云端 Agent"),
    ("super_agent", "Super Agent · 长任务工作台"),
    ("personal_agent", "Personal Agent · 个人助手"),
    ("coding_agent", "编程与研发 Agent"),
]

INFRA_CAT_LABELS = {
    "sandbox_runtime": "云沙箱与运行时",
    "memory_context": "团队与个人记忆",
    "protocol_observability": "协议与可观测",
    "engineering_practice": "工程实践",
    "open_source_repo": "开源项目",
}

POLICY_KIND_LABELS = {
    "regulation": "监管规则",
    "export_control": "出口管制",
    "data_privacy": "数据留存",
    "security_cve": "安全漏洞",
    "vendor_risk": "供应链风险",
}

ACTION_KIND_LABELS = {
    "try": "值得试",
    "adopt_idea": "可借鉴",
    "monitor": "持续盯",
    "guard": "防踩坑",
}

APPLICABILITY_LABELS = {
    "adopt_now": "可直接引入",
    "experiment": "值得试点对比",
    "reference_only": "仅借鉴思路",
}


def format_metric_value(value: Any, unit: str) -> str:
    val_str = f"{value}"
    if not unit:
        return val_str
    if unit.startswith("%"):
        return f"{val_str}{unit}"
    return f"{val_str} {unit}"


def build_daily_view(report: dict[str, Any]) -> dict[str, Any]:
    """Compute shared non-empty sections and dynamic Chinese numbering."""
    models_data = report.get("models") or {}
    model_items = models_data.get("items") or []
    market_deltas = models_data.get("market_deltas") or []
    has_models = bool(model_items or market_deltas)

    tracks_raw = (report.get("agents") or {}).get("tracks") or {}
    active_tracks = [
        {"key": key, "label": label, "items": tracks_raw.get(key) or []}
        for key, label in TRACK_META
        if tracks_raw.get(key)
    ]
    has_agents = bool(active_tracks)

    infra_items = (report.get("infra_practice") or {}).get("items") or []
    has_infra = bool(infra_items)

    st = report.get("signals_takeaways") or {}
    policy_items = st.get("policy_security") or []
    interview_items = st.get("interviews") or []
    action_items = st.get("actions") or []
    has_signals = bool(policy_items or interview_items or action_items)

    sections: list[dict[str, Any]] = []
    candidates = [
        ("agents", "Agent 产品演进", has_agents),
        ("models", "模型与算力定价", has_models),
        ("infra", "Agent 底座、记忆与工程实践", has_infra),
        ("signals", "风险合规、观点与可试启示", has_signals),
    ]
    idx = 0
    for sid, title, active in candidates:
        if active:
            sections.append({"id": sid, "num": CN_NUMBERS[idx], "title": title})
            idx += 1

    watchlist = report.get("watchlist") or []
    return {
        "sections": sections,
        "section_map": {s["id"]: s for s in sections},
        "model_items": model_items,
        "market_deltas": market_deltas,
        "active_tracks": active_tracks,
        "infra_items": infra_items,
        "policy_items": policy_items,
        "interview_items": interview_items,
        "action_items": action_items,
        "watchlist": watchlist,
        "all_empty": len(sections) == 0,
    }


def build_weekly_view(report: dict[str, Any]) -> dict[str, Any]:
    tracks_raw = report.get("agent_tracks") or {}
    weekly_track_meta = [*TRACK_META, ("infra_practice", "底座、记忆与工程实践")]
    active_tracks = []
    for key, label in weekly_track_meta:
        block = tracks_raw.get(key) or {}
        if block.get("updates") or block.get("headline_trend"):
            active_tracks.append({"key": key, "label": label, **block})

    models_update = report.get("models_update") or []
    deep_reads = report.get("deep_reads") or []
    nwf = report.get("next_week_focus") or {}
    risks = nwf.get("risks") or []
    next_actions = nwf.get("next_actions") or []

    sections: list[dict[str, Any]] = []
    candidates = [
        ("themes", "本周核心趋势主线", bool(report.get("weekly_themes"))),
        ("agents", "Agent 赛道与底座周度演进", bool(active_tracks)),
        ("deep_reads", "本周产品深拆与工程借鉴", bool(deep_reads)),
        ("models", "模型格局与路由坐标更新", bool(models_update)),
        ("focus", "风险合规与下周重点", bool(risks or next_actions)),
    ]
    idx = 0
    for sid, title, active in candidates:
        if active:
            sections.append({"id": sid, "num": CN_NUMBERS[idx], "title": title})
            idx += 1

    return {
        "sections": sections,
        "section_map": {s["id"]: s for s in sections},
        "models_update": models_update,
        "active_tracks": active_tracks,
        "deep_reads": deep_reads,
        "risks": risks,
        "next_actions": next_actions,
    }


def _jinja_env(autoescape_exts: list[str]) -> Environment:
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=select_autoescape(autoescape_exts),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.globals.update(
        stage_labels=STAGE_LABELS,
        region_labels=REGION_LABELS,
        importance_labels=IMPORTANCE_LABELS,
        infra_cat_labels=INFRA_CAT_LABELS,
        policy_kind_labels=POLICY_KIND_LABELS,
        action_kind_labels=ACTION_KIND_LABELS,
        applicability_labels=APPLICABILITY_LABELS,
        format_metric=format_metric_value,
    )
    return env


def render_bundle(
    report: dict[str, Any],
    *,
    output_dir: Path,
    stem: str,
) -> tuple[Path, Path]:
    """Render both HTML and Markdown natively from a single report dict."""
    rtype = report.get("type")
    if rtype not in {"daily", "weekly"}:
        raise ValueError(f"Unsupported report type: {rtype!r}")
    view = build_daily_view(report) if rtype == "daily" else build_weekly_view(report)

    output_dir.mkdir(parents=True, exist_ok=True)
    html_env = _jinja_env(["html", "j2"])
    md_env = _jinja_env([])

    html_text = html_env.get_template(f"{rtype}.html.j2").render(report=report, view=view)
    md_text = md_env.get_template(f"{rtype}.md.j2").render(report=report, view=view).strip() + "\n"

    html_path = output_dir / f"{stem}.html"
    md_path = output_dir / f"{stem}.md"
    html_path.write_text(html_text, encoding="utf-8")
    md_path.write_text(md_text, encoding="utf-8")
    return html_path, md_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Render v2 report JSON to HTML and Markdown")
    parser.add_argument("json_path", type=Path)
    parser.add_argument("--output-dir", type=Path, default=None)
    parser.add_argument("--stem", default="report")
    args = parser.parse_args()
    data = json.loads(args.json_path.read_text(encoding="utf-8"))
    out_dir = args.output_dir or args.json_path.parent
    html_path, md_path = render_bundle(data, output_dir=out_dir, stem=args.stem)
    print(json.dumps({"html": str(html_path), "md": str(md_path)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
