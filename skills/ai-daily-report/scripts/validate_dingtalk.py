#!/usr/bin/env python3
"""Check DingTalk published text, table cells, and heading outline against final report."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re

from bs4 import BeautifulSoup

SEPARATOR_ROW = re.compile(r"^\s*\|?(?:\s*:?-+:?\s*\|)+\s*:?-+:?\s*\|?\s*$")


def validate_heading_outline(html_path: Path, block_payload: dict) -> None:
    if block_payload.get("success") is not True or block_payload.get("hasMore") is not False:
        raise ValueError("DingTalk block readback must succeed and contain every page")
    soup = BeautifulSoup(html_path.read_text(encoding="utf-8"), "html.parser")
    container = soup.select_one(".container")
    if container is None:
        raise ValueError("Report HTML has no .container")
    for node in container.select("nav, footer"):
        node.decompose()
    normalize = lambda text: " ".join(text.split())
    expected = [
        (int(node.name[1]), normalize(node.get_text()))
        for node in container.find_all(re.compile(r"^h[1-6]$"))
    ]
    actual = []
    for block in block_payload["blocks"]:
        if block["blockType"] != "heading":
            continue
        heading = block["element"]["heading"]
        level = heading["level"]
        actual.append((int(str(level).removeprefix("heading-")), normalize(heading["text"])))
    if not expected or actual != expected:
        raise ValueError(f"DingTalk heading outline differs from HTML: expected={expected!r}, actual={actual!r}")


def _unwrap_autolinks(text: str) -> str:
    return re.sub(r"<(https?://[^>\s]+)>", r"\1", text)


def _strip_emphasis(text: str) -> str:
    # Preserve literal '*' inside inline code spans such as `a**b**c`.
    parts = re.split(r"(`[^`\n]+`)", text)
    out: list[str] = []
    for idx, part in enumerate(parts):
        if idx % 2 == 1:
            out.append(part)
            continue
        prev = None
        cur = part
        while cur != prev:
            prev = cur
            cur = re.sub(r"\*\*([^*\n]+)\*\*", r"\1", cur)
            cur = re.sub(r"(?<!\w)\*([^*\n]+)\*(?!\w)", r"\1", cur)
        out.append(cur)
    return "".join(out)


def _normalize_cell(text: str) -> str:
    text = _unwrap_autolinks(_strip_emphasis(text))
    text = text.replace("\\|", "|")
    return re.sub(r"[\s`_\\]", "", text)


def _extract_tables(markdown: str) -> list[list[list[str]]]:
    tables: list[list[list[str]]] = []
    current: list[list[str]] = []
    for raw_line in markdown.splitlines():
        line = raw_line.strip()
        if line.startswith("|") and line.endswith("|"):
            if SEPARATOR_ROW.match(line):
                continue
            cells = [_normalize_cell(c) for c in line.strip("|").split("|")]
            current.append(cells)
        else:
            if current:
                tables.append(current)
                current = []
    if current:
        tables.append(current)
    return tables


def _normalize_markdown(text: str) -> str:
    # Keep comparison operators (<, >), punctuation, literal '*' (e.g. A* search), and C/C++ intact.
    # Strip only paired Markdown emphasis markers, list/heading/rule tokens, and URL autolink brackets.
    text = _unwrap_autolinks(_strip_emphasis(text))
    text = re.sub(r"^\s*\|?[\s:|-]+\|?\s*$", "", text, flags=re.M)
    text = re.sub(r"^\s*(?:#+\s*|-\s*|\d+\.\s*)", "", text, flags=re.M)
    return re.sub(r"[\s`|\\]", "", text)


def validate_readback_text(markdown_path: Path, read_payload: dict) -> None:
    if read_payload.get("success") is not True or not isinstance(read_payload.get("markdown"), str):
        raise ValueError("DingTalk full-text readback must succeed")
    expected_md = markdown_path.read_text(encoding="utf-8")
    actual_md = read_payload["markdown"]

    expected_tables = _extract_tables(expected_md)
    actual_tables = _extract_tables(actual_md)
    if expected_tables != actual_tables:
        raise ValueError("DingTalk table structure or cell content differs from final Markdown")

    expected = _normalize_markdown(expected_md)
    actual = _normalize_markdown(actual_md)
    if not expected or actual != expected:
        raise ValueError("DingTalk full text differs from final Markdown after formatting normalization")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("html_path", type=Path)
    parser.add_argument("blocks_json", type=Path)
    parser.add_argument("markdown_path", type=Path)
    parser.add_argument("readback_json", type=Path)
    args = parser.parse_args()
    validate_heading_outline(args.html_path, json.loads(args.blocks_json.read_text(encoding="utf-8")))
    validate_readback_text(args.markdown_path, json.loads(args.readback_json.read_text(encoding="utf-8")))
    print("DingTalk full text and heading outline verified")


if __name__ == "__main__":
    main()
