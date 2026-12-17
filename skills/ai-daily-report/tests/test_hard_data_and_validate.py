from hard_data import compute_hard_data_delta
from time_window import compute_daily_window
from validate import validate_daily


def _sample_daily(window):
    return {
        "version": "2.0",
        "type": "daily",
        "date": "2026-11-28",
        "window": window,
        "generated_at": "2026-11-28T07:10:00+08:00",
        "coverage_note": "已完成预抓与补充搜索。",
        "highlights": [{"point": "Kortix 发布共享云盘与前置确认", "detail": "定时任务默认暂停试跑。", "ref_url": "https://kortix.com/changelog/releases"}],
        "models": {
            "items": [
                {
                    "title": "d1.3-ultra 决策模型评测",
                    "vendor": "Liquid AI",
                    "region": "US",
                    "tier": "brief",
                    "release_stage": "ga",
                    "published_at": "2026-11-28T02:25:00+08:00",
                    "published_at_confidence": "exact",
                    "summary": "文档决策 77.23 分，输入单价 0.042 美元/Mtok。",
                    "takeaway": "适合固定选项文档提取。",
                    "source_name": "Artificial Analysis",
                    "source_url": "https://artificialanalysis.ai/decision-models/d1-3-ultra",
                    "dedup_key": "liquid-d13-ultra",
                }
            ],
            "market_deltas": [],
        },
        "agents": {
            "tracks": {
                "team_cloud": [
                    {
                        "title": "Kortix v0.16.6 上线共享卷与前置确认",
                        "product": "Kortix CompanyOS",
                        "release_stage": "ga",
                        "importance": "core",
                        "published_at": "2026-11-27T20:00:00+08:00",
                        "published_at_confidence": "exact",
                        "summary": "新增共享卷、Skill 上下文占比与定时任务试跑。",
                        "takeaway": "值得参考无人值守定时任务的先试跑后激活机制。",
                        "source_name": "Kortix Changelog",
                        "source_url": "https://kortix.com/changelog/releases",
                        "dedup_key": "kortix-v0166",
                    }
                ],
                "super_agent": [],
                "personal_agent": [],
                "coding_agent": [],
            }
        },
        "infra_practice": {"items": []},
        "signals_takeaways": {"policy_security": [], "interviews": [], "actions": []},
    }


def test_hard_data_delta_cases():
    curr = {
        "sources": {
            "openrouter": {
                "unit": "USD/Mtok",
                "models": [
                    {"model": "m-new", "input_price_per_mtok": 1.0},
                    {"model": "m-changed", "input_price_per_mtok": 0.15},
                    {"model": "m-unit", "input_price_per_mtok": 2.0, "unit": "CNY/Mtok"},
                ],
            }
        }
    }
    prev = {
        "sources": {
            "openrouter": {
                "unit": "USD/Mtok",
                "models": [
                    {"model": "m-changed", "input_price_per_mtok": 0.30},
                    {"model": "m-unit", "input_price_per_mtok": 1.0, "unit": "USD/Mtok"},
                ],
            }
        }
    }

    # No baseline -> only new_entry
    no_base = compute_hard_data_delta(None, curr, prev_date=None, curr_date="2026-11-28")
    assert all(d["status"] == "new_entry" for d in no_base)

    # Multi-day baseline (e.g., 2026-11-25 -> 2026-11-28)
    deltas = compute_hard_data_delta(prev, curr, prev_date="2026-11-25", curr_date="2026-11-28")
    by_m = {d["model"]: d for d in deltas}
    assert by_m["m-new"]["status"] == "new_entry"
    assert by_m["m-changed"]["status"] == "changed"
    assert by_m["m-changed"]["prev_date"] == "2026-11-25"
    assert by_m["m-changed"]["change_pct"] == -50.0
    assert by_m["m-unit"]["status"] == "unit_mismatch"
    assert by_m["m-unit"]["delta"] is None


def test_validate_daily_catches_tampered_delta_and_duplicate_dedup():
    window = compute_daily_window("2026-11-28", "2026-11-28T07:06:14+08:00", prev_window_end=None)
    manifest = {"version": "2.0", "date": "2026-11-28", "window": window}
    deltas = [
        {
            "source": "openrouter",
            "model": "m-changed",
            "metric": "input_price_per_mtok",
            "unit": "USD/Mtok",
            "prev_date": "2026-11-25",
            "curr_date": "2026-11-28",
            "old_value": 0.30,
            "new_value": 0.15,
            "delta": -0.15,
            "change_pct": -50.0,
            "status": "changed",
        }
    ]
    report = _sample_daily(window)
    report["models"]["market_deltas"] = [
        {
            "kind": "delta",
            "source": "openrouter",
            "subject": "m-changed",
            "metric": "input_price_per_mtok",
            "unit": "USD/Mtok",
            "prev_date": "2026-11-25",
            "curr_date": "2026-11-28",
            "old_value": 0.30,
            "new_value": 0.15,
            "delta": -0.15,
            "change_pct": -50.0,
        }
    ]
    assert validate_daily(report, manifest=manifest, hard_data_deltas=deltas) == []

    # Hand-edited old_value fails validation
    report["models"]["market_deltas"][0]["old_value"] = 0.50
    errs = validate_daily(report, manifest=manifest, hard_data_deltas=deltas)
    assert any("does not match computed hard_data_delta" in e for e in errs)

    # Duplicate dedup_key fails validation
    report["models"]["market_deltas"][0]["old_value"] = 0.30
    report["agents"]["tracks"]["team_cloud"][0]["dedup_key"] = "liquid-d13-ultra"
    errs2 = validate_daily(report, manifest=manifest, hard_data_deltas=deltas)
    assert any("duplicate dedup_key" in e for e in errs2)


def test_validate_daily_catches_tampered_delta_pct_hostless_url_and_misdated_snapshot(tmp_path):
    from hard_data import load_snapshot

    window = compute_daily_window("2026-11-28", "2026-11-28T07:06:14+08:00", prev_window_end=None)
    manifest = {"version": "2.0", "date": "2026-11-28", "window": window}
    deltas = [
        {
            "source": "openrouter",
            "model": "m-changed",
            "metric": "input_price_per_mtok",
            "unit": "USD/Mtok",
            "prev_date": "2026-11-25",
            "curr_date": "2026-11-28",
            "old_value": 1.0,
            "new_value": 2.0,
            "delta": 1.0,
            "change_pct": 100.0,
            "status": "changed",
        }
    ]
    report = _sample_daily(window)
    report["models"]["market_deltas"] = [
        {
            "kind": "delta",
            "source": "openrouter",
            "subject": "m-changed",
            "metric": "input_price_per_mtok",
            "unit": "USD/Mtok",
            "prev_date": "2026-11-25",
            "curr_date": "2026-11-28",
            "old_value": 1.0,
            "new_value": 2.0,
            "delta": -1.0,
            "change_pct": -100.0,
        }
    ]
    errs = validate_daily(report, manifest=manifest, hard_data_deltas=deltas)
    assert any("does not match computed hard_data_delta" in e for e in errs)

    # Bad URLs (hostless query, invalid IPv6 literal, non-numeric port) fail cleanly without crashing
    report["models"]["market_deltas"] = []
    for bad_url in ("https:///no-host", "https://?q=1", "https://[oops", "https://example.com:notaport"):
        report["models"]["items"][0]["source_url"] = bad_url
        url_errs = validate_daily(report, manifest=manifest, hard_data_deltas=deltas)
        assert any("invalid" in e or "does not match" in e for e in url_errs), f"failed to reject {bad_url}"

    # Snapshots without observed_at or with mismatched observed_at calendar date are rejected
    snap_dir = tmp_path / "cache/2000-01-01"
    snap_dir.mkdir(parents=True)
    import json
    (snap_dir / "hard_data_snapshot.json").write_text(json.dumps({
        "version": "2.0",
        "date": "2000-01-01",
        "sources": {"openrouter": {"observed_at": "2026-11-28T10:00:00+08:00", "models": []}},
    }))
    assert load_snapshot(tmp_path, "2000-01-01") is None
    (snap_dir / "hard_data_snapshot.json").write_text(json.dumps({
        "version": "2.0",
        "date": "2000-01-01",
        "sources": {"openrouter": {"models": []}},
    }))
    assert load_snapshot(tmp_path, "2000-01-01") is None


def test_hard_data_basis_changed_cutover_and_cache_price_fields():
    prev = {
        "sources": {
            "openrouter": {
                "unit": "USD/Mtok",
                "models": [
                    {"model": "minimax/minimax-m3.1-flash", "input_price_per_mtok": 0.075, "output_price_per_mtok": 0.3},
                    {"model": "openai/gpt-6.2-astra", "input_price_per_mtok": 8.0, "cache_read_price_per_mtok": 0.4},
                ],
            }
        }
    }
    curr_cutover = {
        "sources": {
            "openrouter": {
                "unit": "USD/Mtok",
                "models": [
                    {
                        "model": "minimax/minimax-m3.1-flash",
                        "input_price_per_mtok": 0.15,
                        "output_price_per_mtok": 0.6,
                        "pricing_basis": "standard_peak",
                    },
                    {"model": "openai/gpt-6.2-astra", "input_price_per_mtok": 8.0, "cache_read_price_per_mtok": 0.2},
                ],
            }
        }
    }
    deltas = compute_hard_data_delta(prev, curr_cutover, prev_date="2026-11-29", curr_date="2026-11-30")
    by_key = {(d["model"], d["metric"]): d for d in deltas}
    assert by_key[("minimax/minimax-m3.1-flash", "input_price_per_mtok")]["status"] == "basis_changed"
    assert by_key[("minimax/minimax-m3.1-flash", "input_price_per_mtok")]["delta"] is None
    assert by_key[("openai/gpt-6.2-astra", "cache_read_price_per_mtok")]["status"] == "changed"
    assert by_key[("openai/gpt-6.2-astra", "cache_read_price_per_mtok")]["change_pct"] == -50.0


def test_validate_daily_allows_optional_takeaway_and_five_highlights():
    window = compute_daily_window("2026-11-28", "2026-11-28T07:06:14+08:00", prev_window_end=None)
    manifest = {"version": "2.0", "date": "2026-11-28", "window": window}
    report = _sample_daily(window)
    report["highlights"] = [
        {"point": f"要点 {idx}", "detail": f"事实说明 {idx}。", "ref_url": f"https://example.test/{idx}"}
        for idx in range(1, 6)
    ]
    report["models"]["items"][0].pop("takeaway")
    report["agents"]["tracks"]["team_cloud"][0]["takeaway"] = ""
    report["infra_practice"]["items"] = [
        {
            "title": "QMD 混合检索",
            "category": "memory_context",
            "summary": "本地 Markdown 混合检索。",
            "source_name": "GitHub",
            "source_url": "https://github.com/tobi/qmd",
            "dedup_key": "tobi-qmd-no-takeaway",
        }
    ]
    assert validate_daily(report, manifest=manifest, hard_data_deltas=[]) == []

    report["highlights"].append({"point": "第 6 条", "detail": "超过上限。", "ref_url": "https://example.test/6"})
    errs = validate_daily(report, manifest=manifest, hard_data_deltas=[])
    assert any("schema.highlights" in e and "too long" in e for e in errs)
