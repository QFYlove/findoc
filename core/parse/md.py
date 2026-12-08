"""Markdown 按一级、二级标题切分为“逻辑页”，并解析管道表格。"""

from __future__ import annotations

import re
from pathlib import Path

from ..models import Page

MAX_PAGE_CHARS = 4000
_HEADING = re.compile(r"^#{1,2}\s")
_TABLE_SEP = re.compile(r"^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")


def parse_md(path: Path) -> list[Page]:
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("gb18030", errors="replace")

    sections: list[list[str]] = [[]]
    size = 0
    for line in text.splitlines():
        if (_HEADING.match(line) and size > 0) or size > MAX_PAGE_CHARS:
            sections.append([])
            size = 0
        sections[-1].append(line)
        size += len(line.strip())

    pages = []
    for lines in sections:
        body = "\n".join(l.rstrip() for l in lines if l.strip())
        if body:
            pages.append(Page(page=len(pages) + 1, text=body, tables=_tables(lines)))
    return pages


def _tables(lines: list[str]) -> list[list[list[str]]]:
    tables: list[list[list[str]]] = []
    i = 0
    while i < len(lines) - 1:
        if "|" in lines[i] and _TABLE_SEP.match(lines[i + 1].strip()):
            rows = [_row(lines[i])]
            i += 2
            while i < len(lines) and "|" in lines[i]:
                rows.append(_row(lines[i]))
                i += 1
            tables.append(rows)
        else:
            i += 1
    return tables


def _row(line: str) -> list[str]:
    cells = line.strip().strip("|").split("|")
    return [c.strip() for c in cells]
