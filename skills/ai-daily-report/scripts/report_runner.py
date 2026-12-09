#!/usr/bin/env python3
"""Deterministic runner CLI for AIReport v2.0."""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

from dotenv import dotenv_values
import yaml

from archive import archive_bundle, cleanup_cache
from hard_data import compute_hard_data_delta, find_previous_snapshot, load_snapshot
from prefetch import format_prefetch_digest, run_prefetch
from render import render_bundle
from report_history import check_report_advisories, load_recent_history
from send_state import SendStateError, already_sent, atomic_write_json, load_send_state, locked_ledger, record_delivery_result
from time_window import SHANGHAI, compute_daily_window, parse_aware_shanghai, rolling_week_dates
from validate import validate_daily, validate_weekly

SCRIPT_DIR = Path(__file__).resolve().parent
SKILL_ROOT = SCRIPT_DIR.parent
SOURCES_DIR = SKILL_ROOT / "sources"

_EMAIL_KIND_PATTERN = re.compile(r"kind=(\S+)\s*$")


def _load_yaml(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, payload: Any) -> Path:
    atomic_write_json(path, payload)
    return path


def _append_run_log(run_log: Path, line: str) -> None:
    run_log.parent.mkdir(parents=True, exist_ok=True)
    with run_log.open("a", encoding="utf-8") as handle:
        handle.write(line.rstrip() + "\n")


def _now_shanghai_iso() -> str:
    return datetime.now(SHANGHAI).isoformat(timespec="seconds")


def _validate_email_env(env_path: Path) -> tuple[bool, str]:
    if not env_path.exists():
        return False, f"env file not found: {env_path}"
    env = {k: v for k, v in dotenv_values(env_path).items() if v is not None}
    sender = env.get("GMAIL_USER")
    password = env.get("GMAIL_APP_PASSWORD")
    recipients = env.get("REPORT_RECIPIENTS") or env.get("RECIPIENT_EMAIL")
    if not sender or not password or not recipients:
        return False, "GMAIL_USER / GMAIL_APP_PASSWORD / REPORT_RECIPIENTS missing"
    return True, ""


def _yesterday_email_statuses(project_root: Path, target_date: str) -> tuple[str, dict[str, str]]:
    try:
        yesterday = (date.fromisoformat(target_date) - timedelta(days=1)).isoformat()
    except ValueError:
        return "", {}
    log_path = project_root / "cache" / yesterday / "run.log"
    if not log_path.exists():
        return yesterday, {}
    statuses: dict[str, str] = {}
    for line in log_path.read_text(encoding="utf-8").splitlines():
        if "EMAIL" not in line:
            continue
        match = _EMAIL_KIND_PATTERN.search(line)
        kind = match.group(1) if match else "daily"
        if "EMAIL unknown" in line or "EMAIL blocked" in line:
            statuses[kind] = "unknown"
        elif "EMAIL partial" in line:
            statuses[kind] = "partial"
        elif "EMAIL failed" in line:
            statuses[kind] = "failed"
        elif "EMAIL sent" in line or "EMAIL skip already-sent" in line:
            statuses[kind] = "ok"
        elif "EMAIL skipped" in line:
            statuses.setdefault(kind, "dry_run")
    return yesterday, statuses


def _prev_day_window_end(project_root: Path, target_date: str, lookback_days: int = 7) -> str | None:
    target = date.fromisoformat(target_date)
    for offset in range(1, lookback_days + 1):
        prev_day = (target - timedelta(days=offset)).isoformat()
        for candidate in (
            project_root / "reports" / "daily" / f"{prev_day}.json",
            project_root / "cache" / prev_day / "manifest.json",
            project_root / "cache" / prev_day / "report.json",
        ):
            if candidate.exists():
                try:
                    data = _load_json(candidate)
                    end = (data.get("window") or {}).get("end")
                    if isinstance(end, str) and end:
                        return end
                except (OSError, json.JSONDecodeError):
                    continue
    return None


def _next_day_window_start(project_root: Path, target_date: str, lookahead_days: int = 7) -> tuple[str, str, bool] | None:
    target = date.fromisoformat(target_date)
    for offset in range(1, lookahead_days + 1):
        next_day = (target + timedelta(days=offset)).isoformat()
        for candidate in (
            project_root / "reports" / "daily" / f"{next_day}.json",
            project_root / "cache" / next_day / "manifest.json",
            project_root / "cache" / next_day / "report.json",
        ):
            if candidate.exists():
                try:
                    data = _load_json(candidate)
                    win = data.get("window") or {}
                    start = win.get("start")
                    if isinstance(start, str) and start:
                        return next_day, start, bool(win.get("inclusive_start", True))
                except (OSError, json.JSONDecodeError):
                    continue
    return None


def _resolve_delivery_state_dir(project_root: Path, kind: str, date_tag: str, cache_dir: Path) -> Path:
    state_dir = project_root / "cache" / "delivery_state" / kind / date_tag
    legacy_path = cache_dir / "send_state.json"
    new_path = state_dir / "send_state.json"
    with locked_ledger(new_path):
        if legacy_path.exists() or legacy_path.is_symlink():
            if new_path.exists() or new_path.is_symlink():
                raise SendStateError(
                    f"both legacy {legacy_path} and v2 {new_path} exist; reconcile before retrying"
                )
            legacy_state = load_send_state(cache_dir)
            atomic_write_json(new_path, legacy_state)
            legacy_path.replace(cache_dir / "send_state.migrated.json")
    return state_dir


def _should_reuse_pending_archived_bundle(
    project_root: Path,
    kind: str,
    date_tag: str,
    report: dict[str, Any],
    state_dir: Path,
) -> dict[str, Path] | None:
    """Reuse existing archived bundle when resuming a partial/not_submitted SMTP delivery of identical JSON."""
    state = load_send_state(state_dir)
    if state["sent"].get(kind):
        return None
    pending = state.get("deliveries", {}).get(kind)
    if not isinstance(pending, dict) or pending.get("status") not in {"partial", "not_submitted"}:
        return None
    dst_dir = project_root / "reports" / kind
    existing = {ext: dst_dir / f"{date_tag}.{ext}" for ext in ("json", "html", "md")}
    if not all(p.exists() for p in existing.values()):
        return None
    try:
        same_report = _load_json(existing["json"]) == report
    except (OSError, json.JSONDecodeError):
        return None
    if not same_report:
        return None
    if hashlib.sha256(existing["html"].read_bytes()).hexdigest() == pending.get("html_sha256"):
        return existing
    return None


def _send_mail(
    project_root: Path,
    html_path: Path,
    subject: str,
    env_path: Path,
    state_dir: Path,
    state_key: str,
) -> tuple[int, str]:
    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT_DIR / "send_mail.py"),
            str(html_path),
            "--subject",
            subject,
            "--env",
            str(env_path),
            "--state-dir",
            str(state_dir),
            "--state-key",
            state_key,
        ],
        capture_output=True,
        text=True,
        cwd=project_root,
    )
    return proc.returncode, (proc.stdout or proc.stderr).strip()


def _deliver_mail(
    project_root: Path,
    html_path: Path,
    subject: str,
    env_path: Path,
    state_dir: Path,
    state_key: str,
    run_log: Path,
) -> tuple[int, str, dict[str, Any]]:
    previously_sent = already_sent(state_dir, state_key)
    code, output = _send_mail(project_root, html_path, subject, env_path, state_dir, state_key)
    state = load_send_state(state_dir)
    accepted = bool(state["sent"].get(state_key))
    smtp_status = state.get("deliveries", {}).get(state_key, {}).get("status")
    try:
        response = json.loads(output)
    except (TypeError, json.JSONDecodeError):
        response = {}
    sender_outcome = response.get("outcome") if isinstance(response, dict) else None
    if code == 0 and not accepted:
        code, output = 5, "sender returned without durable acceptance receipt; delivery blocked"
    outcome = {4: "partial", 5: "unknown"}.get(code, "failed")
    if accepted:
        code = 0
        outcome = "skipped_existing" if previously_sent or sender_outcome == "skipped_existing" else "sent"
    elif smtp_status == "unknown":
        code, outcome = 5, "unknown"
    elif smtp_status == "partial":
        code, outcome = 4, "partial"
    elif code < 0:
        code, outcome = 5, "unknown"

    delivery_result = record_delivery_result(state_dir, state_key, html_path, outcome)
    log_label = "skip already-sent" if outcome == "skipped_existing" else outcome
    _append_run_log(run_log, f"{_now_shanghai_iso()} EMAIL {log_label} code={code} kind={state_key}")
    if code != 0 and output:
        return code, output, delivery_result
    return code, outcome, delivery_result


def run_daily_init(project_root: Path, target_date: str, now_iso: str) -> tuple[int, str]:
    cache_dir = project_root / "cache" / target_date
    manifest_path = cache_dir / "manifest.json"
    prev_end = _prev_day_window_end(project_root, target_date)
    next_pair = _next_day_window_start(project_root, target_date)

    if manifest_path.exists():
        manifest = _load_json(manifest_path)
        if manifest.get("date") != target_date:
            return 1, f"manifest.date {manifest.get('date')!r} != CLI date {target_date!r}"
        window = manifest["window"]
        if prev_end is not None:
            try:
                prev_dt = parse_aware_shanghai(prev_end, "prev_window_end")
                curr_start_dt = parse_aware_shanghai(window["start"], "window.start")
                curr_end_dt = parse_aware_shanghai(window["end"], "window.end")
            except ValueError as exc:
                return 1, f"invalid daily window: {exc}"
            if prev_dt > curr_start_dt or (prev_dt == curr_start_dt and bool(window.get("inclusive_start", True))):
                archived_exists = (project_root / "reports" / "daily" / f"{target_date}.json").exists()
                if window.get("origin") == "default_0700" and not archived_exists and prev_dt < curr_end_dt:
                    window = compute_daily_window(target_date, window["end"], prev_window_end=prev_end)
                    manifest["window"] = window
                    _write_json(manifest_path, manifest)
                else:
                    return 1, f"existing daily window {window['start']}..{window['end']} overlaps newer prev_end {prev_end}"
        if next_pair is not None:
            next_day, next_start, next_inclusive = next_pair
            curr_end_dt = parse_aware_shanghai(window["end"], "window.end")
            next_start_dt = parse_aware_shanghai(next_start, "next_start")
            if curr_end_dt > next_start_dt or (curr_end_dt == next_start_dt and next_inclusive):
                return 1, f"existing daily window.end {window['end']} overlaps {next_day} window.start {next_start}"
    else:
        try:
            window = compute_daily_window(target_date, now_iso, prev_window_end=prev_end)
        except ValueError as exc:
            return 1, f"invalid daily window: {exc}"
        if next_pair is not None:
            next_day, next_start, next_inclusive = next_pair
            curr_end_dt = parse_aware_shanghai(window["end"], "window.end")
            next_start_dt = parse_aware_shanghai(next_start, "next_start")
            if curr_end_dt > next_start_dt or (curr_end_dt == next_start_dt and next_inclusive):
                return 1, f"daily window.end {window['end']} overlaps existing {next_day} window.start {next_start}"
        manifest = {
            "version": "2.0",
            "type": "daily_manifest",
            "date": target_date,
            "window": window,
            "created_at": now_iso,
        }
        _write_json(manifest_path, manifest)

    run_log = cache_dir / "run.log"
    _append_run_log(
        run_log,
        f"{now_iso} START daily date={target_date} window_start={window['start']} window_end={window['end']} origin={window['origin']}",
    )

    yesterday, email_statuses = _yesterday_email_statuses(project_root, target_date)
    unknown_kinds = sorted(k for k, v in email_statuses.items() if v == "unknown")
    if unknown_kinds:
        return 0, f"{manifest_path}\nDELIVERY_ALERT: {yesterday} 邮件结果未知（{','.join(unknown_kinds)}），先核实 send_state。"
    failed_kinds = sorted(k for k, v in email_statuses.items() if v in {"failed", "partial"})
    if failed_kinds:
        return 0, f"{manifest_path}\nDELIVERY_ALERT: {yesterday} 邮件未全部送达（{','.join(failed_kinds)}），可重跑 finalize-daily 续发。"
    return 0, str(manifest_path)


def run_hard_data_delta(project_root: Path, target_date: str) -> tuple[int, str]:
    curr = load_snapshot(project_root, target_date)
    if curr is None:
        return 1, f"missing hard_data_snapshot.json for {target_date}"
    prev_pair = find_previous_snapshot(project_root, target_date)
    prev_date = prev_pair[0] if prev_pair else None
    prev_payload = prev_pair[1] if prev_pair else None
    deltas = compute_hard_data_delta(prev_payload, curr, prev_date=prev_date, curr_date=target_date)
    out_path = _write_json(
        project_root / "cache" / target_date / "hard_data_delta.json",
        {
            "version": "2.0",
            "date": target_date,
            "baseline_date": prev_date,
            "deltas": deltas,
        },
    )
    return 0, str(out_path)


def _snapshot_observed_for_day(snapshot: dict[str, Any] | None, target_date: str) -> bool:
    if not isinstance(snapshot, dict) or snapshot.get("date") != target_date:
        return False
    sources = snapshot.get("sources")
    if not isinstance(sources, dict) or not sources:
        return False
    for src_payload in sources.values():
        if not isinstance(src_payload, dict):
            return False
        obs = src_payload.get("observed_at")
        if not isinstance(obs, str) or not obs.strip():
            return False
        try:
            if parse_aware_shanghai(obs, "observed_at").date().isoformat() != target_date:
                return False
        except ValueError:
            return False
    return True


def run_daily_prefetch(project_root: Path, target_date: str, *, force: bool = False) -> tuple[int, str]:
    cache_dir = project_root / "cache" / target_date
    manifest_path = cache_dir / "manifest.json"
    if not manifest_path.exists():
        return 1, f"missing {manifest_path}; run init-daily first"
    manifest = _load_json(manifest_path)
    if manifest.get("date") != target_date:
        return 1, f"manifest.date {manifest.get('date')!r} != CLI date {target_date!r}"

    archived_report = project_root / "reports" / "daily" / f"{target_date}.json"
    if archived_report.exists() and not force:
        return (
            1,
            f"daily report for {target_date} is already archived ({archived_report}); "
            "pass --force to write an isolated re-prefetch without overwriting archived evidence",
        )

    whitelist = _load_yaml(SOURCES_DIR / "whitelist.yaml")
    raw_payload, snapshot = run_prefetch(whitelist, manifest["window"], target_date)
    recent_history = load_recent_history(project_root, target_date)

    with locked_ledger(manifest_path):
        if archived_report.exists():
            if not force:
                return (
                    1,
                    f"daily report for {target_date} was archived while prefetch was running ({archived_report}); "
                    "pass --force to write an isolated re-prefetch without overwriting archived evidence",
                )
            # Preserve original archived prefetch/snapshot/delta evidence untouched; write isolated comparison files.
            stamp = datetime.now(SHANGHAI).strftime("%H%M%S")
            isolated_dir = cache_dir / f"reprefetch-{stamp}"
            counter = 1
            while isolated_dir.exists():
                counter += 1
                isolated_dir = cache_dir / f"reprefetch-{stamp}-{counter}"
            _write_json(isolated_dir / "prefetch_raw.json", raw_payload)
            today_str = datetime.now(SHANGHAI).date().isoformat()
            isolated_deltas: list[dict[str, Any]] | None = None
            if target_date == today_str and snapshot is not None and _snapshot_observed_for_day(snapshot, target_date):
                _write_json(isolated_dir / "hard_data_snapshot.json", snapshot)
                prev_pair = find_previous_snapshot(project_root, target_date)
                prev_date = prev_pair[0] if prev_pair else None
                prev_payload = prev_pair[1] if prev_pair else None
                isolated_deltas = compute_hard_data_delta(
                    prev_payload, snapshot, prev_date=prev_date, curr_date=target_date
                )
                _write_json(
                    isolated_dir / "hard_data_delta.json",
                    {
                        "version": "2.0",
                        "date": target_date,
                        "baseline_date": prev_date,
                        "deltas": isolated_deltas,
                    },
                )
            digest_md = format_prefetch_digest(
                raw_payload,
                whitelist,
                target_date,
                hard_data_deltas=isolated_deltas,
                recent_history=recent_history,
            )
            digest_path = isolated_dir / "prefetch_digest.md"
            digest_path.write_text(digest_md, encoding="utf-8")
            _append_run_log(
                cache_dir / "run.log",
                f"REPREFETCH_ISOLATED dir={isolated_dir.name} sources={len(raw_payload['sources'])} ok",
            )
            return 0, str(digest_path)

        _write_json(cache_dir / "prefetch_raw.json", raw_payload)
        today_str = datetime.now(SHANGHAI).date().isoformat()
        historical_skipped = False
        if target_date == today_str and snapshot is not None and _snapshot_observed_for_day(snapshot, target_date):
            _write_json(cache_dir / "hard_data_snapshot.json", snapshot)
            dcode, dmsg = run_hard_data_delta(project_root, target_date)
            if dcode != 0:
                return dcode, dmsg
        else:
            historical_skipped = snapshot is not None
            if load_snapshot(project_root, target_date) is not None:
                dcode, dmsg = run_hard_data_delta(project_root, target_date)
                if dcode != 0:
                    return dcode, dmsg
            else:
                (cache_dir / "hard_data_delta.json").unlink(missing_ok=True)

        deltas_for_digest: list[dict[str, Any]] | None = None
        delta_path = cache_dir / "hard_data_delta.json"
        if delta_path.exists():
            try:
                deltas_for_digest = _load_json(delta_path).get("deltas")
            except (OSError, json.JSONDecodeError):
                deltas_for_digest = None
        digest_md = format_prefetch_digest(
            raw_payload,
            whitelist,
            target_date,
            hard_data_deltas=deltas_for_digest,
            recent_history=recent_history,
        )
        digest_path = cache_dir / "prefetch_digest.md"
        digest_path.write_text(digest_md, encoding="utf-8")
        _append_run_log(
            cache_dir / "run.log",
            f"PREFETCH sources={len(raw_payload['sources'])} historical_snapshot_skipped={historical_skipped} ok",
        )
        return 0, str(digest_path)


def run_daily_finalize(
    project_root: Path,
    target_date: str,
    env_path: Path,
    *,
    dry_run: bool,
    no_email: bool,
) -> tuple[int, str]:
    if not dry_run and not no_email:
        ok, msg = _validate_email_env(env_path)
        if not ok:
            return 1, msg

    cache_dir = project_root / "cache" / target_date
    run_log = cache_dir / "run.log"
    report_path = cache_dir / "report.json"
    manifest_path = cache_dir / "manifest.json"
    if not report_path.exists():
        return 1, f"missing {report_path}"
    if not manifest_path.exists():
        return 1, f"missing {manifest_path}"

    try:
        with locked_ledger(manifest_path):
            if not report_path.exists():
                return 1, f"missing {report_path}"
            if not manifest_path.exists():
                return 1, f"missing {manifest_path}"
            report = _load_json(report_path)
            manifest = _load_json(manifest_path)
            if manifest.get("date") != target_date or report.get("date") != target_date:
                return 1, f"CLI date {target_date!r} does not match manifest/report date ({manifest.get('date')!r}, {report.get('date')!r})"
            delta_path = cache_dir / "hard_data_delta.json"
            deltas: list[dict[str, Any]] = []
            if delta_path.exists() and (not (cache_dir / "hard_data_snapshot.json").exists() or load_snapshot(project_root, target_date) is not None):
                delta_payload = _load_json(delta_path)
                if delta_payload.get("date") == target_date:
                    deltas = delta_payload.get("deltas") or []

            errors = validate_daily(report, manifest=manifest, hard_data_deltas=deltas)
            if errors:
                return 1, "\n".join(errors)

            recent_history = load_recent_history(project_root, target_date)
            advisory_warnings = check_report_advisories(report, recent_history, today=target_date)
            for warn in advisory_warnings:
                _append_run_log(run_log, f"ADVISORY {warn}")

            if dry_run:
                html_path, md_path = render_bundle(report, output_dir=cache_dir, stem="preview")
                _append_run_log(run_log, f"{_now_shanghai_iso()} PREVIEW html={html_path.name} md={md_path.name} ok")
                _append_run_log(run_log, f"{_now_shanghai_iso()} EMAIL skipped (dry-run)")
                _append_run_log(run_log, f"{_now_shanghai_iso()} END daily status=dry_run")
                return 0, json.dumps(
                    {
                        "mode": "dry_run",
                        "html": str(html_path),
                        "md": str(md_path),
                        "advisory_warnings": advisory_warnings,
                    },
                    ensure_ascii=False,
                )

            if no_email:
                html_path, md_path = render_bundle(report, output_dir=cache_dir, stem="report")
                archived = archive_bundle(
                    "daily",
                    target_date,
                    json_path=report_path,
                    html_path=html_path,
                    md_path=md_path,
                    project_root=project_root,
                )
                cleanup_cache(project_root)
                _append_run_log(run_log, f"{_now_shanghai_iso()} ARCHIVE reports/daily/{target_date}.{{json,html,md}} ok")
                _append_run_log(run_log, f"{_now_shanghai_iso()} EMAIL skipped (no-email)")
                _append_run_log(run_log, f"{_now_shanghai_iso()} END daily status=ok")
                return 0, json.dumps(
                    {
                        "mode": "no_email",
                        "advisory_warnings": advisory_warnings,
                        **{k: str(v) for k, v in archived.items()},
                    },
                    ensure_ascii=False,
                )

            state_dir = _resolve_delivery_state_dir(project_root, "daily", target_date, cache_dir)
            reused = _should_reuse_pending_archived_bundle(project_root, "daily", target_date, report, state_dir)
            if reused is not None:
                archived = reused
                _append_run_log(run_log, f"{_now_shanghai_iso()} ARCHIVE reused pending revision reports/daily/{target_date}.html")
            else:
                html_path, md_path = render_bundle(report, output_dir=cache_dir, stem="report")
                archived = archive_bundle(
                    "daily",
                    target_date,
                    json_path=report_path,
                    html_path=html_path,
                    md_path=md_path,
                    project_root=project_root,
                )
                cleanup_cache(project_root)
                _append_run_log(run_log, f"{_now_shanghai_iso()} ARCHIVE reports/daily/{target_date}.{{json,html,md}} ok")
        mail_code, mail_msg, delivery_result = _deliver_mail(
            project_root,
            archived["html"],
            f"AI 晨报 · {target_date}",
            env_path,
            state_dir,
            "daily",
            run_log,
        )
    except SendStateError as exc:
        _append_run_log(run_log, f"{_now_shanghai_iso()} EMAIL blocked kind=daily")
        _append_run_log(run_log, f"{_now_shanghai_iso()} END daily status=email_failed")
        return 5, str(exc)

    if mail_code != 0:
        _append_run_log(run_log, f"{_now_shanghai_iso()} END daily status=email_failed")
        return mail_code, mail_msg
    truthful_mode = (
        "delivered"
        if delivery_result.get("current_revision_delivered") is True
        else ("revision_mismatch" if mail_msg == "sent" else "skipped_existing")
    )
    _append_run_log(run_log, f"{_now_shanghai_iso()} END daily status=ok")
    return 0, json.dumps(
        {
            "mode": truthful_mode,
            "email": mail_msg,
            "current_revision_delivered": delivery_result.get("current_revision_delivered"),
            "sent_html_sha256": delivery_result.get("sent_html_sha256"),
            "current_html_sha256": delivery_result.get("current_html_sha256"),
            "delivery_result": str(state_dir / "delivery_result.json"),
            "advisory_warnings": advisory_warnings,
            **{k: str(v) for k, v in archived.items()},
        },
        ensure_ascii=False,
    )


def run_weekly_init(project_root: Path, end_date: str, now_iso: str) -> tuple[int, str]:
    days = rolling_week_dates(end_date)
    cache_dir = project_root / "cache" / "weekly" / end_date
    sources: list[dict[str, Any]] = []
    for day in days:
        json_arch = project_root / "reports" / "daily" / f"{day}.json"
        md_arch = project_root / "reports" / "daily" / f"{day}.md"
        md_dingtalk = project_root / "reports" / "dingtalk" / day / "report.md"
        if json_arch.exists():
            sources.append({"date": day, "kind": "json", "path": str(json_arch)})
        elif md_arch.exists():
            sources.append({"date": day, "kind": "md_fallback", "path": str(md_arch)})
        elif md_dingtalk.exists():
            sources.append({"date": day, "kind": "md_fallback", "path": str(md_dingtalk)})
        else:
            sources.append({"date": day, "kind": "missing", "path": None})

    manifest = {
        "version": "2.0",
        "type": "weekly_manifest",
        "week_start": days[0],
        "week_end": days[-1],
        "created_at": now_iso,
        "days": sources,
    }
    manifest_path = _write_json(cache_dir / "manifest.json", manifest)
    _append_run_log(cache_dir / "run.log", f"{now_iso} START weekly week={days[0]}..{days[-1]}")
    return 0, str(manifest_path)


def run_weekly_finalize(
    project_root: Path,
    end_date: str,
    env_path: Path,
    *,
    dry_run: bool,
    no_email: bool,
) -> tuple[int, str]:
    if not dry_run and not no_email:
        ok, msg = _validate_email_env(env_path)
        if not ok:
            return 1, msg

    cache_dir = project_root / "cache" / "weekly" / end_date
    run_log = cache_dir / "run.log"
    report_path = cache_dir / "report.json"
    manifest_path = cache_dir / "manifest.json"
    if not report_path.exists():
        return 1, f"missing {report_path}"
    if not manifest_path.exists():
        return 1, f"missing {manifest_path}"

    report = _load_json(report_path)
    manifest = _load_json(manifest_path)
    if manifest.get("week_end") != end_date or report.get("week_end") != end_date:
        return 1, f"CLI end_date {end_date!r} does not match manifest/report week_end ({manifest.get('week_end')!r}, {report.get('week_end')!r})"
    errors = validate_weekly(report, manifest=manifest)
    if errors:
        return 1, "\n".join(errors)

    if dry_run:
        html_path, md_path = render_bundle(report, output_dir=cache_dir, stem="preview")
        _append_run_log(run_log, f"{_now_shanghai_iso()} PREVIEW html={html_path.name} md={md_path.name} ok")
        _append_run_log(run_log, f"{_now_shanghai_iso()} EMAIL skipped (dry-run)")
        _append_run_log(run_log, f"{_now_shanghai_iso()} END weekly status=dry_run")
        return 0, json.dumps({"mode": "dry_run", "html": str(html_path), "md": str(md_path)}, ensure_ascii=False)

    if no_email:
        html_path, md_path = render_bundle(report, output_dir=cache_dir, stem="report")
        archived = archive_bundle(
            "weekly",
            end_date,
            json_path=report_path,
            html_path=html_path,
            md_path=md_path,
            project_root=project_root,
        )
        cleanup_cache(project_root)
        _append_run_log(run_log, f"{_now_shanghai_iso()} ARCHIVE reports/weekly/{end_date}.{{json,html,md}} ok")
        _append_run_log(run_log, f"{_now_shanghai_iso()} EMAIL skipped (no-email)")
        _append_run_log(run_log, f"{_now_shanghai_iso()} END weekly status=ok")
        return 0, json.dumps({"mode": "no_email", **{k: str(v) for k, v in archived.items()}}, ensure_ascii=False)

    subject = f"AI 周报 · {report['week_start']} ~ {end_date}"
    try:
        state_dir = _resolve_delivery_state_dir(project_root, "weekly", end_date, cache_dir)
        reused = _should_reuse_pending_archived_bundle(project_root, "weekly", end_date, report, state_dir)
        if reused is not None:
            archived = reused
            _append_run_log(run_log, f"{_now_shanghai_iso()} ARCHIVE reused pending revision reports/weekly/{end_date}.html")
        else:
            html_path, md_path = render_bundle(report, output_dir=cache_dir, stem="report")
            archived = archive_bundle(
                "weekly",
                end_date,
                json_path=report_path,
                html_path=html_path,
                md_path=md_path,
                project_root=project_root,
            )
            cleanup_cache(project_root)
            _append_run_log(run_log, f"{_now_shanghai_iso()} ARCHIVE reports/weekly/{end_date}.{{json,html,md}} ok")
        mail_code, mail_msg, delivery_result = _deliver_mail(
            project_root,
            archived["html"],
            subject,
            env_path,
            state_dir,
            "weekly",
            run_log,
        )
    except SendStateError as exc:
        _append_run_log(run_log, f"{_now_shanghai_iso()} EMAIL blocked kind=weekly")
        _append_run_log(run_log, f"{_now_shanghai_iso()} END weekly status=email_failed")
        return 5, str(exc)

    if mail_code != 0:
        _append_run_log(run_log, f"{_now_shanghai_iso()} END weekly status=email_failed")
        return mail_code, mail_msg
    truthful_mode = (
        "delivered"
        if delivery_result.get("current_revision_delivered") is True
        else ("revision_mismatch" if mail_msg == "sent" else "skipped_existing")
    )
    _append_run_log(run_log, f"{_now_shanghai_iso()} END weekly status=ok")
    return 0, json.dumps(
        {
            "mode": truthful_mode,
            "email": mail_msg,
            "current_revision_delivered": delivery_result.get("current_revision_delivered"),
            "sent_html_sha256": delivery_result.get("sent_html_sha256"),
            "current_html_sha256": delivery_result.get("current_html_sha256"),
            "delivery_result": str(state_dir / "delivery_result.json"),
            **{k: str(v) for k, v in archived.items()},
        },
        ensure_ascii=False,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="AIReport v2.0 runner")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_id = sub.add_parser("init-daily")
    p_id.add_argument("--date", required=True)
    p_id.add_argument("--now", required=True)

    p_pf = sub.add_parser("prefetch-daily")
    p_pf.add_argument("--date", required=True)
    p_pf.add_argument("--force", action="store_true")

    p_hd = sub.add_parser("hard-data-delta")
    p_hd.add_argument("--date", required=True)

    p_fd = sub.add_parser("finalize-daily")
    p_fd.add_argument("--date", required=True)
    p_fd.add_argument("--env", type=Path, default=Path(".env"))
    p_fd.add_argument("--dry-run", action="store_true")
    p_fd.add_argument("--no-email", action="store_true")

    p_iw = sub.add_parser("init-weekly")
    p_iw.add_argument("--end-date", required=True)
    p_iw.add_argument("--now", required=True)

    p_fw = sub.add_parser("finalize-weekly")
    p_fw.add_argument("--end-date", required=True)
    p_fw.add_argument("--env", type=Path, default=Path(".env"))
    p_fw.add_argument("--dry-run", action="store_true")
    p_fw.add_argument("--no-email", action="store_true")

    args = parser.parse_args()
    root = Path.cwd()
    if args.cmd == "init-daily":
        code, msg = run_daily_init(root, args.date, args.now)
    elif args.cmd == "prefetch-daily":
        code, msg = run_daily_prefetch(root, args.date, force=args.force)
    elif args.cmd == "hard-data-delta":
        code, msg = run_hard_data_delta(root, args.date)
    elif args.cmd == "finalize-daily":
        code, msg = run_daily_finalize(root, args.date, args.env, dry_run=args.dry_run, no_email=args.no_email)
    elif args.cmd == "init-weekly":
        code, msg = run_weekly_init(root, args.end_date, args.now)
    else:
        code, msg = run_weekly_finalize(root, args.end_date, args.env, dry_run=args.dry_run, no_email=args.no_email)

    print(msg, file=sys.stdout if code == 0 else sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
