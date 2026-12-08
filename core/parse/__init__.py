from __future__ import annotations

from pathlib import Path

from ..errors import FindocError
from ..models import ParsedDocument


def parse_document(doc_id: str, path: Path, kind: str) -> ParsedDocument:
    if kind == "pdf":
        from .pdf import parse_pdf

        pages = parse_pdf(path)
    elif kind == "docx":
        from .docx import parse_docx

        pages = parse_docx(path)
    elif kind == "md":
        from .md import parse_md

        pages = parse_md(path)
    elif kind == "doc":
        raise FindocError("UNSUPPORTED_FORMAT", "暂不支持老格式 .doc", "用 Word 另存为 .docx 后上传")
    else:
        raise FindocError("UNSUPPORTED_FORMAT", f"无法识别的文档格式：{path.name}")
    if not any(p.text.strip() or p.tables for p in pages):
        raise FindocError("UNSUPPORTED_FORMAT", "文档中没有可提取的文字")
    return ParsedDocument(doc_id=doc_id, type=kind, pages=pages)
