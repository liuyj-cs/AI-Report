#!/usr/bin/env python3
"""Archive rendered report JSON, HTML, and Markdown bundles and clean old cache dirs."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time

CACHE_RETENTION_DAYS = 14
TYPE_DIRS = {"daily": "daily", "weekly": "weekly"}
PRESERVED_CACHE_FILES = {
    "send_state.json",
    "send_state.migrated.json",
    "delivery_result.json",
    "delivery_results",
    "hard_data_snapshot.json",
}


def _write_temp_copy(src: Path, dst_dir: Path, prefix: str) -> Path:
    dst_dir.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{prefix}.", dir=dst_dir)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(src.read_bytes())
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return tmp_path


def archive_bundle(
    report_type: str,
    date_tag: str,
    *,
    json_path: Path,
    html_path: Path,
    md_path: Path,
    project_root: Path,
) -> dict[str, Path]:
    if report_type not in TYPE_DIRS:
        raise ValueError(f"Unknown report_type: {report_type}")
    dst_dir = project_root / "reports" / TYPE_DIRS[report_type]
    targets = {
        "json": dst_dir / f"{date_tag}.json",
        "html": dst_dir / f"{date_tag}.html",
        "md": dst_dir / f"{date_tag}.md",
    }
    sources = {"json": json_path, "html": html_path, "md": md_path}
    staged: dict[str, Path] = {}
    backups: dict[str, Path | None] = {}
    replaced: list[str] = []
    rollback_failed = False
    try:
        for key in ("json", "html", "md"):
            staged[key] = _write_temp_copy(sources[key], dst_dir, targets[key].name)
            dst = targets[key]
            backups[key] = _write_temp_copy(dst, dst_dir, f"{dst.name}.bak") if dst.exists() else None
        for key in ("json", "html", "md"):
            os.replace(staged[key], targets[key])
            staged.pop(key)
            replaced.append(key)
    except BaseException:
        for key in reversed(replaced):
            bak = backups.get(key)
            dst = targets[key]
            try:
                if bak is not None and bak.exists():
                    os.replace(bak, dst)
                    backups[key] = None
                else:
                    dst.unlink(missing_ok=True)
            except OSError:
                rollback_failed = True
        raise
    finally:
        for tmp in staged.values():
            tmp.unlink(missing_ok=True)
        if not rollback_failed:
            for bak in backups.values():
                if bak is not None:
                    bak.unlink(missing_ok=True)
    return targets


def _iter_cache_leaf_dirs(cache_dir: Path) -> list[Path]:
    leaf_dirs: list[Path] = []
    for child in cache_dir.iterdir():
        if not child.is_dir():
            continue
        if child.name == "delivery_state":
            continue
        if child.name == "weekly":
            for weekly_dir in child.iterdir():
                if weekly_dir.is_dir():
                    leaf_dirs.append(weekly_dir)
            continue
        leaf_dirs.append(child)
    return leaf_dirs


def cleanup_cache(project_root: Path, retention_days: int = CACHE_RETENTION_DAYS) -> int:
    cache_dir = project_root / "cache"
    if not cache_dir.exists():
        return 0
    now_days = int(time.time()) // 86400
    removed = 0
    for child in _iter_cache_leaf_dirs(cache_dir):
        mtime_days = int(child.stat().st_mtime) // 86400
        if (now_days - mtime_days) <= retention_days:
            continue
        dir_cleaned = False
        for entry in list(child.iterdir()):
            if entry.name in PRESERVED_CACHE_FILES or entry.is_symlink() and entry.name in PRESERVED_CACHE_FILES:
                continue
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry)
            else:
                entry.unlink()
            dir_cleaned = True
        if not any(child.iterdir()):
            child.rmdir()
            dir_cleaned = True
        if dir_cleaned:
            removed += 1
    return removed


def main() -> int:
    parser = argparse.ArgumentParser(description="Clean expired cache directories")
    parser.add_argument("--cleanup", action="store_true", required=True)
    args = parser.parse_args()
    removed = cleanup_cache(Path.cwd())
    print(f"cleaned {removed} stale cache dirs")
    return 0


if __name__ == "__main__":
    sys.exit(main())
