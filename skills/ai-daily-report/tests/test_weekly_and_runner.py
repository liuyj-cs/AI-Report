import json
import os
import time

from archive import cleanup_cache
from report_history import canonicalize_url, check_report_advisories, load_recent_history, repo_seen_within_cooldown
from report_runner import run_daily_finalize, run_daily_init, run_weekly_finalize, run_weekly_init
from time_window import compute_daily_window


def _sample_daily_payload(window):
    return {
        "version": "2.0",
        "type": "daily",
        "date": "2026-11-28",
        "window": window,
        "generated_at": "2026-11-28T07:10:00+08:00",
        "coverage_note": "覆盖完成。",
        "highlights": [{"point": "Kortix 更新", "detail": "新增共享卷。"}],
        "models": {"items": [], "market_deltas": []},
        "agents": {
            "tracks": {
                "team_cloud": [
                    {
                        "title": "Kortix 共享卷上线",
                        "product": "Kortix",
                        "release_stage": "ga",
                        "importance": "core",
                        "published_at": "2026-11-28T01:00:00+08:00",
                        "published_at_confidence": "exact",
                        "summary": "共享盘和前置确认。",
                        "takeaway": "值得借鉴。",
                        "source_name": "Kortix",
                        "source_url": "https://kortix.com/changelog/releases",
                        "dedup_key": "kortix-1",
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
                    "title": "QMD 检索",
                    "category": "memory_context",
                    "summary": "本地混合检索。",
                    "takeaway": "接入 Layer 2。",
                    "source_name": "GitHub",
                    "source_url": "https://github.com/tobi/qmd",
                    "dedup_key": "qmd-1",
                    "repo_slug": "tobi/qmd",
                }
            ]
        },
        "signals_takeaways": {"policy_security": [], "interviews": [], "actions": []},
    }


def test_daily_dry_run_and_no_email_without_env(tmp_path):
    code, _ = run_daily_init(tmp_path, "2026-11-28", "2026-11-28T07:06:14+08:00")
    assert code == 0
    manifest = json.loads((tmp_path / "cache/2026-11-28/manifest.json").read_text())
    report = _sample_daily_payload(manifest["window"])
    (tmp_path / "cache/2026-11-28/report.json").write_text(json.dumps(report, ensure_ascii=False))

    # Dry-run succeeds without .env and does NOT archive into reports/ or write seen_repos.json
    code, out = run_daily_finalize(tmp_path, "2026-11-28", tmp_path / ".env", dry_run=True, no_email=False)
    assert code == 0
    dry_payload = json.loads(out)
    assert dry_payload["advisory_warnings"] == []
    assert (tmp_path / "cache/2026-11-28/preview.html").exists()
    assert (tmp_path / "cache/2026-11-28/preview.md").exists()
    assert not (tmp_path / "reports/daily/2026-11-28.html").exists()
    assert not (tmp_path / "cache/seen_repos.json").exists()

    # --no-email archives .json, .html, .md bundle; cross-day history reads directly from reports/daily/*.json
    code2, _ = run_daily_finalize(tmp_path, "2026-11-28", tmp_path / ".env", dry_run=False, no_email=True)
    assert code2 == 0
    for ext in ("json", "html", "md"):
        assert (tmp_path / f"reports/daily/2026-11-28.{ext}").exists()
    assert not (tmp_path / "cache/seen_repos.json").exists()
    history = load_recent_history(tmp_path, "2026-11-29")
    assert "tobi/qmd" in history["repos"]
    warnings = check_report_advisories(report, history, today="2026-11-29")
    assert any("tobi/qmd" in w and "advisory cooldown 30d" in w for w in warnings)
    assert any("repeat URL+dedup_key" in w for w in warnings)


def test_weekly_mixed_inputs_and_clean_zh_labels(tmp_path):
    # Mix: 1 archived JSON, 1 dingtalk MD fallback, rest missing
    (tmp_path / "reports/daily").mkdir(parents=True)
    (tmp_path / "reports/daily/2026-11-28.json").write_text('{"version":"2.0"}')
    (tmp_path / "reports/dingtalk/2026-11-24").mkdir(parents=True)
    (tmp_path / "reports/dingtalk/2026-11-24/report.md").write_text("# AI 晨报")

    code, mpath = run_weekly_init(tmp_path, "2026-11-28", "2026-11-28T08:00:00+08:00")
    assert code == 0
    manifest = json.loads(open(mpath).read())
    by_day = {d["date"]: d["kind"] for d in manifest["days"]}
    assert by_day["2026-11-28"] == "json"
    assert by_day["2026-11-24"] == "md_fallback"
    assert by_day["2026-11-23"] == "missing"

    weekly_payload = {
        "version": "2.0",
        "type": "weekly",
        "week_start": "2026-11-22",
        "week_end": "2026-11-28",
        "generated_at": "2026-11-28T08:10:00+08:00",
        "source_days": {
            "used": ["2026-11-28"],
            "missing": ["2026-11-22", "2026-11-23", "2026-11-25", "2026-11-26", "2026-11-27"],
            "fallback_md": ["2026-11-24"],
        },
        "coverage_note": "聚合本周可用日报与周级补充搜索。",
        "weekly_themes": [
            {"theme": "无人值守任务普遍加设前置确认门", "synthesis": "多家平台开始默认暂停新建定时任务。", "key_events": ["Kortix v0.16.6"]}
        ],
        "models_update": [
            {
                "tier_label": "决策专用",
                "headline": "d1.3-ultra 文档判断性价比占优",
                "changes": "AA 决策指数 76.43，输入 $0.042/Mtok。",
                "routing_implication": "可纳入固定选项文档提取路由候选。",
                "sources": [{"title": "AA 评测", "url": "https://artificialanalysis.ai/decision-models/d1-3-ultra", "date": "2026-11-28"}],
            }
        ],
        "agent_tracks": {
            "team_cloud": {
                "headline_trend": "共享卷与前置审批成为标配。",
                "updates": [{"product": "Kortix", "what_happened": "上线共享云盘。", "takeaway": "值得借鉴。", "url": "https://kortix.com/changelog/releases", "date": "2026-11-27"}],
            },
            "super_agent": {"headline_trend": "", "updates": []},
            "personal_agent": {"headline_trend": "", "updates": []},
            "coding_agent": {"headline_trend": "", "updates": []},
            "infra_practice": {"headline_trend": "", "updates": []},
        },
        "deep_reads": [
            {
                "title": "AI-First 团队记忆五层架构",
                "source_name": "工程实践",
                "url": "https://github.com/tobi/qmd",
                "summary": "用 Git 真相源加混合检索替代全自动黑盒向量库。",
                "engineering_takeaway": "团队先做 QMD 检索再考虑动态记忆。",
                "applicability": "experiment",
            }
        ],
        "next_week_focus": {
            "risks": [],
            "next_actions": [{"title": "测试 QMD 混合检索", "kind": "try", "detail": "用 10 条团队真题跑一次检索基线。"}],
        },
    }
    (tmp_path / "cache/weekly/2026-11-28/report.json").write_text(json.dumps(weekly_payload, ensure_ascii=False))
    wcode, _ = run_weekly_finalize(tmp_path, "2026-11-28", tmp_path / ".env", dry_run=False, no_email=True)
    assert wcode == 0
    html_text = (tmp_path / "reports/weekly/2026-11-28.html").read_text(encoding="utf-8")
    md_text = (tmp_path / "reports/weekly/2026-11-28.md").read_text(encoding="utf-8")
    assert "值得试点对比" in html_text and "值得试" in md_text
    for leaked in ("EXPERIMENT", "this_week", "small_lt_10"):
        assert leaked not in html_text
        assert leaked not in md_text


def test_cleanup_cache_preserves_delivery_state_and_hard_data_snapshot(tmp_path):
    old_cache = tmp_path / "cache/2026-10-01"
    old_cache.mkdir(parents=True)
    (old_cache / "prefetch_raw.json").write_text("{}")
    (old_cache / "hard_data_snapshot.json").write_text('{"version":"2.0","date":"2026-10-01","sources":{}}')
    old_time = time.time() - 20 * 86400
    os.utime(old_cache, (old_time, old_time))

    delivery = tmp_path / "cache/delivery_state/daily/2026-10-01"
    delivery.mkdir(parents=True)
    (delivery / "send_state.json").write_text("{}")
    os.utime(delivery, (old_time, old_time))

    removed = cleanup_cache(tmp_path, retention_days=14)
    assert removed == 1
    assert not (old_cache / "prefetch_raw.json").exists()
    assert (old_cache / "hard_data_snapshot.json").exists()
    assert (delivery / "send_state.json").exists()


def test_recent_history_backfill_horizon_url_anchors_interviews_and_churn(tmp_path):
    arch_dir = tmp_path / "reports/daily"
    arch_dir.mkdir(parents=True)

    # Archive OpenViking on 2026-12-02 and 2026-12-08, plus an interview 18 days before 2026-12-09 (2026-11-21)
    for day, title, slug, url in (
        ("2026-12-02", "OpenViking v1", "volcengine/OpenViking", "https://ai.google.dev/gemini-api/docs/changelog#12-02-2026"),
        ("2026-12-08", "OpenViking v2", "volcengine/OpenViking", "https://ai.google.dev/gemini-api/docs/changelog#12-08-2026"),
    ):
        w = compute_daily_window(day, f"{day}T07:05:00+08:00", prev_window_end=None)
        rep = _sample_daily_payload(w)
        rep["date"] = day
        rep["agents"]["tracks"]["team_cloud"][0]["product"] = "Cindy"
        rep["agents"]["tracks"]["team_cloud"][0]["source_url"] = f"https://github.com/makecindy/cindy/releases/tag/{day}"
        rep["agents"]["tracks"]["team_cloud"][0]["dedup_key"] = f"cindy-{day}"
        rep["infra_practice"]["items"][0]["repo_slug"] = slug
        rep["infra_practice"]["items"][0]["title"] = title
        rep["infra_practice"]["items"][0]["source_url"] = url
        rep["infra_practice"]["items"][0]["dedup_key"] = f"ov-{day}"
        (arch_dir / f"{day}.json").write_text(json.dumps(rep, ensure_ascii=False))

    # Add 2 more archived days for Cindy (12-03, 12-04) so 12-05 sees 3 distinct days in last 7d
    for day in ("2026-12-03", "2026-12-04"):
        w = compute_daily_window(day, f"{day}T07:05:00+08:00", prev_window_end=None)
        rep = _sample_daily_payload(w)
        rep["date"] = day
        rep["agents"]["tracks"]["team_cloud"][0]["product"] = "Cindy"
        rep["agents"]["tracks"]["team_cloud"][0]["source_url"] = f"https://github.com/makecindy/cindy/releases/tag/{day}"
        rep["agents"]["tracks"]["team_cloud"][0]["dedup_key"] = f"cindy-{day}"
        rep["infra_practice"]["items"] = []
        (arch_dir / f"{day}.json").write_text(json.dumps(rep, ensure_ascii=False))

    # Archive an interview on 2026-11-21 (18d before 2026-12-09 -> inside 21d interview horizon, outside 14d event horizon)
    w_old = compute_daily_window("2026-11-21", "2026-11-21T07:05:00+08:00", prev_window_end=None)
    rep_old = _sample_daily_payload(w_old)
    rep_old["date"] = "2026-11-21"
    rep_old["agents"]["tracks"]["team_cloud"] = []
    rep_old["infra_practice"]["items"] = []
    rep_old["signals_takeaways"]["interviews"] = [
        {
            "person": "Jane Doe",
            "org": "Lab",
            "title": "Long-horizon Agent Interview",
            "core_views": ["view 1"],
            "source_name": "X",
            "source_url": "https://twitter.com/OpenRouter/status/999?utm_source=digest",
            "published_at": "2026-11-20",
            "dedup_key": "interview-jane",
        }
    ]
    (arch_dir / "2026-11-21.json").write_text(json.dumps(rep_old, ensure_ascii=False))

    # Dry-run draft in cache/2026-12-04 must NOT pollute archived history
    (tmp_path / "cache/2026-12-04").mkdir(parents=True)
    (tmp_path / "cache/2026-12-04/report.json").write_text('{"invalid": true}')

    # Backfill check on 2026-12-05 sees 12-02 (3d ago) and NEVER leaks future 12-08
    hist_05 = load_recent_history(tmp_path, "2026-12-05")
    assert "2026-12-08" not in hist_05["scanned_dates"]
    assert repo_seen_within_cooldown("volcengine/OpenViking", hist_05, target_date="2026-12-05") == ("2026-12-02", 3)

    # URL canonicalization preserves changelog fragments while normalizing twitter.com -> x.com and dropping utm_* & X share params
    assert canonicalize_url("https://ai.google.dev/gemini-api/docs/changelog#12-02-2026") != canonicalize_url(
        "https://ai.google.dev/gemini-api/docs/changelog#12-08-2026"
    )
    assert canonicalize_url("https://twitter.com/OpenRouter/status/999?utm_source=digest") == canonicalize_url(
        "https://x.com/openrouter/status/999/?s=20&t=abc123"
    )
    # Duplicate query keys preserve relative value order (stable sort by key only)
    assert canonicalize_url("https://example.com/q?a=1&a=2") != canonicalize_url("https://example.com/q?a=2&a=1")

    # Corrupted (non-UTF-8) or malformed-list archive files are skipped without breaking history loading
    (arch_dir / "2026-12-01.json").write_bytes(b"\xff\xfe\x00bad")
    (arch_dir / "2026-11-30.json").write_text(json.dumps({"infra_practice": {"items": 123}, "models": {"items": "bad"}}))
    hist_resilient = load_recent_history(tmp_path, "2026-12-05")
    assert "2026-12-01" in hist_resilient["unreadable_dates"]
    assert "2026-12-02" in hist_resilient["scanned_dates"]

    # Draft on 2026-12-05 citing a NEW changelog anchor does not false-alarm URL, but flags Cindy 3d churn + OpenViking repo
    w05 = compute_daily_window("2026-12-05", "2026-12-05T07:05:00+08:00", prev_window_end=None)
    draft05 = _sample_daily_payload(w05)
    draft05["date"] = "2026-12-05"
    draft05["agents"]["tracks"]["team_cloud"][0]["product"] = "Cindy"
    draft05["agents"]["tracks"]["team_cloud"][0]["source_url"] = "https://github.com/makecindy/cindy/releases/tag/2026-12-05"
    draft05["agents"]["tracks"]["team_cloud"][0]["dedup_key"] = "cindy-2026-12-05"
    draft05["infra_practice"]["items"][0]["repo_slug"] = "volcengine/OpenViking"
    draft05["infra_practice"]["items"][0]["source_url"] = "https://ai.google.dev/gemini-api/docs/changelog#12-05-2026"
    draft05["infra_practice"]["items"][0]["dedup_key"] = "ov-2026-12-05"
    adv05 = check_report_advisories(draft05, hist_05, today="2026-12-05")
    assert any("volcengine/OpenViking" in w and "3d ago on 2026-12-02" in w for w in adv05)
    assert any("high-frequency product Cindy" in w and "3 distinct days" in w for w in adv05)
    assert not any("repeat URL" in w for w in adv05)

    # Draft on 2026-12-09 repeating the 2026-11-21 interview via x.com normalized URL triggers 21d advisory
    hist_09 = load_recent_history(tmp_path, "2026-12-09")
    w09 = compute_daily_window("2026-12-09", "2026-12-09T07:05:00+08:00", prev_window_end=None)
    draft09 = _sample_daily_payload(w09)
    draft09["date"] = "2026-12-09"
    draft09["agents"]["tracks"]["team_cloud"] = []
    draft09["infra_practice"]["items"] = []
    draft09["signals_takeaways"]["interviews"] = [
        {
            "person": "Jane Doe",
            "org": "Lab",
            "title": "Long-horizon Agent Interview (repost)",
            "core_views": ["view 1"],
            "source_name": "X",
            "source_url": "https://x.com/openrouter/status/999",
            "published_at": "2026-11-20",
            "dedup_key": "interview-jane-new-key",
        }
    ]
    adv09 = check_report_advisories(draft09, hist_09, today="2026-12-09")
    assert any("repeat URL in interviews" in w and "2026-11-21" in w and "18d ago" in w for w in adv09)


def test_weekly_init_ignores_unarchived_cache_draft_for_archived_md_or_missing(tmp_path):
    (tmp_path / "reports/daily").mkdir(parents=True)
    (tmp_path / "reports/daily/2026-11-27.md").write_text("# Archived MD")
    # Unarchived cache drafts for both 11-27 (which has archived MD) and 11-26 (draft only)
    (tmp_path / "cache/2026-11-27").mkdir(parents=True)
    (tmp_path / "cache/2026-11-27/report.json").write_text('{"draft": true}')
    (tmp_path / "cache/2026-11-26").mkdir(parents=True)
    (tmp_path / "cache/2026-11-26/report.json").write_text('{"draft": true}')

    code, mpath = run_weekly_init(tmp_path, "2026-11-28", "2026-11-28T08:00:00+08:00")
    assert code == 0
    manifest = json.loads(open(mpath).read())
    by_day = {d["date"]: d for d in manifest["days"]}
    assert by_day["2026-11-27"]["kind"] == "md_fallback"
    assert by_day["2026-11-27"]["path"].endswith("reports/daily/2026-11-27.md")
    assert by_day["2026-11-26"]["kind"] == "missing"
    assert by_day["2026-11-26"]["path"] is None


def test_weekly_finalize_email_delivery_succeeds_cleanly(tmp_path, monkeypatch):
    import report_runner
    from send_state import delivery_attempt

    (tmp_path / ".env").write_text("GMAIL_USER=u@example.com\nGMAIL_APP_PASSWORD=p\nREPORT_RECIPIENTS=r@example.com\n")
    (tmp_path / "reports/daily").mkdir(parents=True)
    (tmp_path / "reports/daily/2026-11-28.json").write_text('{"version":"2.0"}')
    assert run_weekly_init(tmp_path, "2026-11-28", "2026-11-28T08:00:00+08:00")[0] == 0

    weekly_payload = {
        "version": "2.0",
        "type": "weekly",
        "week_start": "2026-11-22",
        "week_end": "2026-11-28",
        "generated_at": "2026-11-28T08:10:00+08:00",
        "source_days": {
            "used": ["2026-11-28"],
            "missing": ["2026-11-22", "2026-11-23", "2026-11-24", "2026-11-25", "2026-11-26", "2026-11-27"],
            "fallback_md": [],
        },
        "coverage_note": "本周汇总。",
        "weekly_themes": [{"theme": "T", "synthesis": "S", "key_events": ["E"]}],
        "models_update": [],
        "agent_tracks": {k: {"headline_trend": "", "updates": []} for k in ("team_cloud", "super_agent", "personal_agent", "coding_agent", "infra_practice")},
        "deep_reads": [],
        "next_week_focus": {"risks": [], "next_actions": []},
    }
    (tmp_path / "cache/weekly/2026-11-28/report.json").write_text(json.dumps(weekly_payload, ensure_ascii=False))

    def fake_send(_root, html_path, subject, _env, sdir, skey):
        with delivery_attempt(sdir, skey, subject, html_path.read_bytes(), "u@example.com", ["r@example.com"]) as att:
            att.record_result({"r@example.com": "accepted"}, retries=0, error=None, smtp_codes={"r@example.com": 250})
        return 0, json.dumps({"outcome": "sent", "code": 0})

    monkeypatch.setattr(report_runner, "_send_mail", fake_send)
    code, out = run_weekly_finalize(tmp_path, "2026-11-28", tmp_path / ".env", dry_run=False, no_email=False)
    assert code == 0
    payload = json.loads(out)
    assert payload["mode"] == "delivered"
    assert payload["email"] == "sent"
    assert "advisory_warnings" not in payload


def test_archive_bundle_rolls_back_on_partial_replace_failure(tmp_path, monkeypatch):
    import archive

    dst = tmp_path / "reports/daily"
    dst.mkdir(parents=True)
    for ext in ("json", "html", "md"):
        (dst / f"2026-11-28.{ext}").write_text(f"old-{ext}")

    src_dir = tmp_path / "cache/2026-11-28"
    src_dir.mkdir(parents=True)
    for ext in ("json", "html", "md"):
        (src_dir / f"new.{ext}").write_text(f"new-{ext}")

    real_replace = archive.os.replace
    calls = {"n": 0}

    def flaky_replace(src, target):
        calls["n"] += 1
        if calls["n"] == 3:
            raise OSError("disk full on 3rd file")
        return real_replace(src, target)

    monkeypatch.setattr(archive.os, "replace", flaky_replace)
    try:
        archive.archive_bundle(
            "daily",
            "2026-11-28",
            json_path=src_dir / "new.json",
            html_path=src_dir / "new.html",
            md_path=src_dir / "new.md",
            project_root=tmp_path,
        )
        raise AssertionError("expected OSError")
    except OSError:
        pass
    for ext in ("json", "html", "md"):
        assert (dst / f"2026-11-28.{ext}").read_text() == f"old-{ext}"


def test_legacy_send_state_migrated_and_revised_html_reports_skipped_existing(tmp_path, monkeypatch):
    import hashlib
    import report_runner
    from send_state import record_sent

    (tmp_path / ".env").write_text("GMAIL_USER=u@example.com\nGMAIL_APP_PASSWORD=p\nREPORT_RECIPIENTS=r@example.com\n")
    code, _ = run_daily_init(tmp_path, "2026-11-28", "2026-11-28T07:06:14+08:00")
    assert code == 0
    cache_dir = tmp_path / "cache/2026-11-28"
    manifest = json.loads((cache_dir / "manifest.json").read_text())
    report = _sample_daily_payload(manifest["window"])
    (cache_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False))

    # Pre-existing legacy v1 receipt in cache/{date}/send_state.json for an older HTML hash
    legacy_html = cache_dir / "legacy.html"
    legacy_html.write_text("<html>old version</html>")
    old_hash = hashlib.sha256(legacy_html.read_bytes()).hexdigest()
    record_sent(cache_dir, "daily", "AI 晨报 · 2026-11-28", artifact_path=legacy_html)

    # Mock _send_mail to simulate send_mail.py returning skipped_existing without SMTP
    monkeypatch.setattr(
        report_runner,
        "_send_mail",
        lambda *_args, **_kwargs: (0, json.dumps({"outcome": "skipped_existing", "code": 0})),
    )

    fcode, fout = run_daily_finalize(tmp_path, "2026-11-28", tmp_path / ".env", dry_run=False, no_email=False)
    assert fcode == 0
    payload = json.loads(fout)
    assert payload["mode"] == "skipped_existing"
    assert payload["current_revision_delivered"] is False
    assert payload["sent_html_sha256"] == old_hash
    assert (tmp_path / "cache/delivery_state/daily/2026-11-28/send_state.json").exists()
    assert (tmp_path / "cache/delivery_state/daily/2026-11-28/delivery_result.json").exists()
    assert not (cache_dir / "send_state.json").exists()
    assert (cache_dir / "send_state.migrated.json").exists()


def test_window_gap_skip_day_chaining_overlap_guard_and_historical_snapshot_skip(tmp_path, monkeypatch):
    import report_runner

    # Day 26 locked until 06:58:00; Day 27 skipped; Day 28 chains back to Day 26
    c0, _ = run_daily_init(tmp_path, "2026-11-26", "2026-11-26T06:58:00+08:00")
    assert c0 == 0
    c1, _ = run_daily_init(tmp_path, "2026-11-28", "2026-11-28T07:05:00+08:00")
    assert c1 == 0
    m28 = json.loads((tmp_path / "cache/2026-11-28/manifest.json").read_text())
    assert m28["window"]["origin"] == "chained_prev_end"
    assert m28["window"]["start"] == "2026-11-26T06:58:00+08:00"

    # Attempting to backfill 2026-11-27 past 2026-11-28T07:05:00+08:00 fails overlap guard
    cov, msg = run_daily_init(tmp_path, "2026-11-27", "2026-11-28T08:00:00+08:00")
    assert cov == 1 and "overlaps" in msg

    bad_dir = tmp_path / "cache/2026-11-29"
    bad_dir.mkdir(parents=True)
    m28_copy = json.loads((tmp_path / "cache/2026-11-28/manifest.json").read_text())
    r28_copy = _sample_daily_payload(m28_copy["window"])
    (bad_dir / "manifest.json").write_text(json.dumps(m28_copy, ensure_ascii=False))
    (bad_dir / "report.json").write_text(json.dumps(r28_copy, ensure_ascii=False))
    mismatch_code, mismatch_msg = run_daily_finalize(tmp_path, "2026-11-29", tmp_path / ".env", dry_run=True, no_email=True)
    assert mismatch_code == 1 and "does not match" in mismatch_msg

    # Equal-boundary overlap check: 2026-11-28 default_0700 includes 2026-11-27T07:00:00+08:00, so
    # backfilling 2026-11-27 ending at 07:00 must either upgrade default_0700 or fail overlap if end==start
    assert run_daily_init(tmp_path, "2026-11-20", "2026-11-20T07:05:00+08:00")[0] == 0
    eq_code, eq_msg = run_daily_init(tmp_path, "2026-11-19", "2026-11-19T07:00:00+08:00")
    assert eq_code == 1 and "overlaps" in eq_msg

    # Historical prefetch OR cross-midnight observed_at does NOT overwrite target snapshot
    ch, _ = run_daily_init(tmp_path, "2000-01-01", "2000-01-01T07:05:00+08:00")
    assert ch == 0
    monkeypatch.setattr(
        report_runner,
        "run_prefetch",
        lambda _w, win, _d: (
            {"version": "2.0", "date": "2000-01-01", "window": win, "sources": []},
            {"version": "2.0", "date": "2000-01-01", "sources": {"openrouter": {"observed_at": "2026-11-28T10:00:00+08:00", "models": []}}},
        ),
    )
    pcode, _ = report_runner.run_daily_prefetch(tmp_path, "2000-01-01")
    assert pcode == 0
    assert not (tmp_path / "cache/2000-01-01/hard_data_snapshot.json").exists()


def test_validate_weekly_rejects_false_source_days_unknown_kind_and_date_mismatch(tmp_path):
    from validate import validate_weekly

    (tmp_path / "reports/daily").mkdir(parents=True)
    (tmp_path / "reports/daily/2026-11-28.json").write_text('{"version":"2.0"}')
    _, mpath = run_weekly_init(tmp_path, "2026-11-28", "2026-11-28T08:00:00+08:00")
    manifest = json.loads(open(mpath).read())
    bad_weekly = {
        "version": "2.0",
        "type": "weekly",
        "week_start": "2026-11-22",
        "week_end": "2026-11-28",
        "generated_at": "2026-11-28T08:10:00+08:00",
        "source_days": {"used": ["2026-11-28", "2026-11-23", "2026-10-01"], "missing": [], "fallback_md": []},
        "coverage_note": "覆盖",
        "weekly_themes": [{"theme": "T", "synthesis": "S", "key_events": ["E"]}],
        "models_update": [],
        "agent_tracks": {k: {"headline_trend": "", "updates": []} for k in ("team_cloud", "super_agent", "personal_agent", "coding_agent", "infra_practice")},
        "deep_reads": [],
        "next_week_focus": {"risks": [], "next_actions": []},
    }
    errs = validate_weekly(bad_weekly, manifest=manifest)
    assert any("source_days.used" in e for e in errs)

    manifest["days"][0]["kind"] = "unknown_kind"
    errs_kind = validate_weekly(bad_weekly, manifest=manifest)
    assert any("unsupported kinds" in e for e in errs_kind)


def test_finalize_run_log_uses_wall_clock_time_not_stale_generated_at(tmp_path):
    code, _ = run_daily_init(tmp_path, "2026-11-28", "2026-11-28T07:06:14+08:00")
    assert code == 0
    manifest = json.loads((tmp_path / "cache/2026-11-28/manifest.json").read_text())
    report = _sample_daily_payload(manifest["window"])
    report["generated_at"] = "2026-11-28T00:01:02+08:00"
    (tmp_path / "cache/2026-11-28/report.json").write_text(json.dumps(report, ensure_ascii=False))

    code2, _ = run_daily_finalize(tmp_path, "2026-11-28", tmp_path / ".env", dry_run=False, no_email=True)
    assert code2 == 0
    log_lines = (tmp_path / "cache/2026-11-28/run.log").read_text(encoding="utf-8").splitlines()
    email_lines = [line for line in log_lines if "EMAIL skipped (no-email)" in line]
    assert len(email_lines) == 1
    assert not email_lines[0].startswith("2026-11-28T00:01:02+08:00")


def test_prefetch_archived_protection_and_force_isolation(tmp_path, monkeypatch):
    import report_runner

    assert run_daily_init(tmp_path, "2026-11-28", "2026-11-28T07:06:14+08:00")[0] == 0
    cache_dir = tmp_path / "cache/2026-11-28"
    manifest = json.loads((cache_dir / "manifest.json").read_text())
    (cache_dir / "prefetch_raw.json").write_text('{"original": true}')
    (cache_dir / "hard_data_delta.json").write_text('{"date": "2026-11-28", "deltas": [{"status": "changed"}]}')

    report = _sample_daily_payload(manifest["window"])
    (cache_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False))
    assert run_daily_finalize(tmp_path, "2026-11-28", tmp_path / ".env", dry_run=False, no_email=True)[0] == 0

    monkeypatch.setattr(
        report_runner,
        "run_prefetch",
        lambda _w, win, _d: ({"version": "2.0", "date": "2026-11-28", "window": win, "sources": []}, None),
    )

    # Default re-prefetch on an archived day is blocked to protect original evidence
    code_blocked, msg_blocked = report_runner.run_daily_prefetch(tmp_path, "2026-11-28", force=False)
    assert code_blocked == 1 and "already archived" in msg_blocked
    assert json.loads((cache_dir / "prefetch_raw.json").read_text()) == {"original": True}

    # Forced re-prefetch writes into isolated subdirectory without overwriting original raw or delta
    today_iso = report_runner.datetime.now(report_runner.SHANGHAI).date().isoformat()
    assert run_daily_init(tmp_path, today_iso, f"{today_iso}T23:59:00+08:00")[0] == 0
    today_cache = tmp_path / f"cache/{today_iso}"
    today_manifest = json.loads((today_cache / "manifest.json").read_text())
    today_rep = _sample_daily_payload(today_manifest["window"])
    today_rep["date"] = today_iso
    today_rep["agents"]["tracks"]["team_cloud"][0]["published_at"] = f"{today_iso}T08:00:00+08:00"
    (today_cache / "report.json").write_text(json.dumps(today_rep, ensure_ascii=False))
    (today_cache / "prefetch_raw.json").write_text('{"archived_today": true}')
    prev_day = (report_runner.date.fromisoformat(today_iso) - report_runner.timedelta(days=1)).isoformat()
    prev_cache = tmp_path / f"cache/{prev_day}"
    prev_cache.mkdir(parents=True, exist_ok=True)
    (prev_cache / "hard_data_snapshot.json").write_text(
        json.dumps(
            {
                "version": "2.0",
                "date": prev_day,
                "sources": {
                    "openrouter": {
                        "observed_at": f"{prev_day}T08:00:00+08:00",
                        "unit": "USD/Mtok",
                        "models": [{"model": "openai/gpt-6.2-astra", "input_price_per_mtok": 8.0}],
                    }
                },
            }
        )
    )

    # Race simulation: finalize-daily archives WHILE non-force run_prefetch is in flight -> blocked under lock!
    def racing_prefetch(_w, win, d):
        if d == today_iso and not (tmp_path / f"reports/daily/{today_iso}.json").exists():
            assert run_daily_finalize(tmp_path, today_iso, tmp_path / ".env", dry_run=False, no_email=True)[0] == 0
        return (
            {"version": "2.0", "date": d, "window": win, "sources": []},
            {
                "version": "2.0",
                "date": d,
                "sources": {
                    "openrouter": {
                        "observed_at": f"{today_iso}T12:00:00+08:00",
                        "unit": "USD/Mtok",
                        "models": [{"model": "openai/gpt-6.2-astra", "input_price_per_mtok": 6.0}],
                    }
                },
            },
        )

    monkeypatch.setattr(report_runner, "run_prefetch", racing_prefetch)
    race_code, race_msg = report_runner.run_daily_prefetch(tmp_path, today_iso, force=False)
    assert race_code == 1 and "archived while prefetch was running" in race_msg
    assert json.loads((today_cache / "prefetch_raw.json").read_text()) == {"archived_today": True}

    code_forced, out_path = report_runner.run_daily_prefetch(tmp_path, today_iso, force=True)
    assert code_forced == 0 and "reprefetch-" in out_path
    assert json.loads((today_cache / "prefetch_raw.json").read_text()) == {"archived_today": True}
    assert not (today_cache / "hard_data_delta.json").exists()
    digest_text = open(out_path, encoding="utf-8").read()
    assert "8.0 → 6.0 USD/Mtok (-25.00%)" in digest_text
    assert "## 七、近期已报道索引" in digest_text


def test_partial_delivery_resumes_archived_html_across_template_change(tmp_path, monkeypatch):
    import report_runner
    from send_state import delivery_attempt

    (tmp_path / ".env").write_text("GMAIL_USER=u@example.com\nGMAIL_APP_PASSWORD=p\nREPORT_RECIPIENTS=a@example.com,b@example.com\n")
    assert run_daily_init(tmp_path, "2026-11-28", "2026-11-28T07:06:14+08:00")[0] == 0
    cache_dir = tmp_path / "cache/2026-11-28"
    manifest = json.loads((cache_dir / "manifest.json").read_text())
    report = _sample_daily_payload(manifest["window"])
    (cache_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False))

    # Simulate an already-archived bundle generated under an earlier HTML template
    dst = tmp_path / "reports/daily"
    dst.mkdir(parents=True)
    old_html_bytes = b"<html>legacy template html before upgrade</html>"
    (dst / "2026-11-28.json").write_text(json.dumps(report, ensure_ascii=False))
    (dst / "2026-11-28.html").write_bytes(old_html_bytes)
    (dst / "2026-11-28.md").write_text("# AI 晨报\n")

    state_dir = tmp_path / "cache/delivery_state/daily/2026-11-28"
    with delivery_attempt(
        state_dir, "daily", "AI 晨报 · 2026-11-28", old_html_bytes, "u@example.com", ["a@example.com", "b@example.com"]
    ) as attempt:
        attempt.record_result({"a@example.com": "accepted", "b@example.com": "refused"}, retries=0, error="450", smtp_codes={})

    sent_paths = []

    def fake_send(_root, html_path, subject, _env, sdir, skey):
        sent_paths.append(html_path.read_bytes())
        with delivery_attempt(
            sdir, skey, subject, html_path.read_bytes(), "u@example.com", ["a@example.com", "b@example.com"]
        ) as att:
            att.record_result({"b@example.com": "accepted"}, retries=0, error=None, smtp_codes={"b@example.com": 250})
        return 0, json.dumps({"outcome": "sent", "code": 0})

    monkeypatch.setattr(report_runner, "_send_mail", fake_send)
    code, out = run_daily_finalize(tmp_path, "2026-11-28", tmp_path / ".env", dry_run=False, no_email=False)
    assert code == 0
    assert sent_paths == [old_html_bytes]
    assert json.loads(out)["mode"] == "delivered"


def test_finalize_holds_lock_across_delta_validation_and_archive(tmp_path, monkeypatch):
    from threading import Event, Thread
    import report_runner
    from hard_data import compute_hard_data_delta
    from validate import validate_daily as real_validate_daily

    today_iso = report_runner.datetime.now(report_runner.SHANGHAI).date().isoformat()
    prev_day = (report_runner.date.fromisoformat(today_iso) - report_runner.timedelta(days=1)).isoformat()
    (tmp_path / f"cache/{prev_day}").mkdir(parents=True)
    prev_snap = {
        "version": "2.0",
        "date": prev_day,
        "sources": {
            "openrouter": {
                "observed_at": f"{prev_day}T08:00:00+08:00",
                "unit": "USD/Mtok",
                "models": [{"model": "openai/gpt-6.2-astra", "input_price_per_mtok": 8.0}],
            }
        },
    }
    (tmp_path / f"cache/{prev_day}/hard_data_snapshot.json").write_text(json.dumps(prev_snap))
    assert run_daily_init(tmp_path, today_iso, f"{today_iso}T23:59:00+08:00")[0] == 0
    today_cache = tmp_path / f"cache/{today_iso}"
    manifest = json.loads((today_cache / "manifest.json").read_text())

    old_snap = {
        "version": "2.0",
        "date": today_iso,
        "sources": {
            "openrouter": {
                "observed_at": f"{today_iso}T08:00:00+08:00",
                "unit": "USD/Mtok",
                "models": [{"model": "openai/gpt-6.2-astra", "input_price_per_mtok": 6.0}],
            }
        },
    }
    (today_cache / "hard_data_snapshot.json").write_text(json.dumps(old_snap))
    old_deltas = compute_hard_data_delta(prev_snap, old_snap, prev_date=prev_day, curr_date=today_iso)
    (today_cache / "hard_data_delta.json").write_text(json.dumps({"version": "2.0", "date": today_iso, "deltas": old_deltas}))

    report = _sample_daily_payload(manifest["window"])
    report["date"] = today_iso
    report["agents"]["tracks"]["team_cloud"][0]["published_at"] = f"{today_iso}T08:00:00+08:00"
    entry = {k: v for k, v in old_deltas[0].items() if k not in ("status", "model")}
    entry.update(kind="delta", subject=old_deltas[0]["model"])
    report["models"]["market_deltas"] = [entry]
    (today_cache / "report.json").write_text(json.dumps(report, ensure_ascii=False))

    in_validate = Event()
    release_validate = Event()

    def hooked_validate(*args, **kwargs):
        errs = real_validate_daily(*args, **kwargs)
        in_validate.set()
        assert release_validate.wait(5)
        return errs

    new_snap = {
        "version": "2.0",
        "date": today_iso,
        "sources": {
            "openrouter": {
                "observed_at": f"{today_iso}T12:00:00+08:00",
                "unit": "USD/Mtok",
                "models": [{"model": "openai/gpt-6.2-astra", "input_price_per_mtok": 4.0}],
            }
        },
    }
    monkeypatch.setattr(report_runner, "validate_daily", hooked_validate)
    monkeypatch.setattr(
        report_runner,
        "run_prefetch",
        lambda _w, win, d: ({"version": "2.0", "date": d, "window": win, "sources": []}, new_snap),
    )

    results = {}
    t_fin = Thread(
        target=lambda: results.setdefault(
            "fin", run_daily_finalize(tmp_path, today_iso, tmp_path / ".env", dry_run=False, no_email=True)
        )
    )
    t_fin.start()
    assert in_validate.wait(5)

    t_pre = Thread(
        target=lambda: results.setdefault("pre", report_runner.run_daily_prefetch(tmp_path, today_iso, force=False))
    )
    t_pre.start()
    release_validate.set()
    t_fin.join(5)
    t_pre.join(5)

    assert results["fin"][0] == 0
    assert results["pre"][0] == 1 and "archived while prefetch was running" in results["pre"][1]
    persisted_deltas = json.loads((today_cache / "hard_data_delta.json").read_text())["deltas"]
    assert persisted_deltas[0]["new_value"] == 6.0
    archived_report = json.loads((tmp_path / f"reports/daily/{today_iso}.json").read_text())
    assert real_validate_daily(archived_report, manifest=manifest, hard_data_deltas=persisted_deltas) == []
