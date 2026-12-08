from __future__ import annotations

from pathlib import Path

import pymupdf

from ..errors import FindocError
from ..models import Page

SCANNED_MIN_CHARS = 20  # 每页少于这么多字视为无文本层
SCANNED_RATIO = 0.8


def parse_pdf(path: Path) -> list[Page]:
    try:
        doc = pymupdf.open(path)
    except (pymupdf.FileDataError, RuntimeError):
        raise FindocError("UNSUPPORTED_FORMAT", "PDF 文件损坏，无法打开")
    with doc:
        if doc.needs_pass:
            raise FindocError("UNSUPPORTED_FORMAT", "PDF 已加密，需要密码", "上传未加密的版本")
        pages = [Page(page=i + 1, text=_clean(p.get_text("text", sort=True))) for i, p in enumerate(doc)]

    empty = sum(1 for p in pages if len(p.text.strip()) < SCANNED_MIN_CHARS)
    if pages and empty / len(pages) >= SCANNED_RATIO:
        raise FindocError("SCANNED_PDF", f"{empty}/{len(pages)} 页没有文本层，判定为扫描件")
    return pages


def extract_tables(path: Path, page_numbers: list[int]) -> dict[int, list[list[list[str]]]]:
    """按需提取指定页的表格（页码从 1 开始）。

    表格识别较慢，年报动辄几百页，因此不在解析阶段全量执行，而是在提取阶段只对相关页调用。
    """
    result: dict[int, list[list[list[str]]]] = {}
    with pymupdf.open(path) as doc:
        for n in page_numbers:
            if not 1 <= n <= doc.page_count:
                continue
            tables = []
            for t in doc[n - 1].find_tables().tables:
                rows = [[_cell(c) for c in row] for row in t.extract()]
                rows = [r for r in rows if any(r)]
                rows = _drop_empty_columns(rows)
                if len(rows) >= 2:
                    tables.append(rows)
            result[n] = tables
    return result


def _drop_empty_columns(rows: list[list[str]]) -> list[list[str]]:
    """线框重叠时会识别出整列为空的伪列，去掉。"""
    if not rows:
        return rows
    width = max(len(r) for r in rows)
    keep = [i for i in range(width) if any(i < len(r) and r[i] for r in rows)]
    return [[r[i] if i < len(r) else "" for i in keep] for r in rows]


def _cell(value: object) -> str:
    return " ".join(str(value).split()) if value is not None else ""


def _clean(text: str) -> str:
    lines = [line.rstrip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line.strip())
