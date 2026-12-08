"""DOCX 没有物理页码，按一级、二级标题（或累计字数）切分为“逻辑页”。"""

from __future__ import annotations

from pathlib import Path

import docx
from docx.table import Table
from docx.text.paragraph import Paragraph

from ..errors import FindocError
from ..models import Page

MAX_PAGE_CHARS = 4000


def parse_docx(path: Path) -> list[Page]:
    try:
        document = docx.Document(str(path))
    except Exception:  # python-docx 对损坏文件会抛出多种异常
        raise FindocError("UNSUPPORTED_FORMAT", "DOCX 文件损坏，无法打开")

    pages: list[Page] = []
    lines: list[str] = []
    tables: list[list[list[str]]] = []
    size = 0

    def flush() -> None:
        nonlocal lines, tables, size
        if lines or tables:
            pages.append(Page(page=len(pages) + 1, text="\n".join(lines), tables=tables))
        lines, tables, size = [], [], 0

    for block in document.iter_inner_content():
        if isinstance(block, Paragraph):
            text = block.text.strip()
            if not text:
                continue
            if (_is_major_heading(block) and size > 0) or size > MAX_PAGE_CHARS:
                flush()
            lines.append(text)
            size += len(text)
        elif isinstance(block, Table):
            rows = _table_rows(block)
            if rows:
                tables.append(rows)
                # 表格内容也写入文本，便于后续关键词定位和引用核对
                lines.extend(" | ".join(r) for r in rows)
                size += sum(len(c) for r in rows for c in r)
    flush()
    return pages


def _is_major_heading(p: Paragraph) -> bool:
    name = (p.style.name if p.style is not None else "") or ""
    return name in ("Title", "Heading 1", "Heading 2") or name.startswith(("标题 1", "标题 2"))


def _table_rows(table: Table) -> list[list[str]]:
    rows: list[list[str]] = []
    for row in table.rows:
        cells: list[str] = []
        prev = None
        for cell in row.cells:
            # 合并单元格在 python-docx 中会重复返回同一个对象
            if cell._tc is prev:
                continue
            prev = cell._tc
            cells.append(" ".join(cell.text.split()))
        if any(cells):
            rows.append(cells)
    return rows
