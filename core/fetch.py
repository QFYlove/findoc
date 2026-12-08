"""下载选中的文档，以文件头确认真实类型。文件名由系统生成（d1.pdf 等），不使用远端文件名。"""

from __future__ import annotations

import shutil
from pathlib import Path

from .config import get_settings
from .errors import FindocError
from .filetype import ext_type, filename_from_disposition, is_docx, sniff
from .models import Document
from .net import HEAD_BYTES, Http


def download(http: Http, doc: Document, docs_dir: Path) -> None:
    assert doc.url
    tmp = docs_dir / f"{doc.id}.download"
    fetched = http.download(doc.url, tmp)
    name = filename_from_disposition(fetched.disposition) or fetched.url
    kind = sniff(fetched.body[:HEAD_BYTES], fetched.content_type, name)
    if kind is None and fetched.body.startswith(b"PK\x03\x04") and is_docx(tmp):
        kind = "docx"
    if kind in (None, "html"):
        tmp.unlink(missing_ok=True)
        if kind == "html":
            raise FindocError("BLOCKED_BY_SITE", "链接返回的是网页而不是文档，可能需要登录或被反爬拦截")
        raise FindocError("UNSUPPORTED_FORMAT", f"无法识别下载的文件类型（{fetched.content_type or '未知'}）")
    _finish(doc, tmp, kind, docs_dir)
    if doc.title.startswith("http") and name and not name.startswith("http"):
        doc.title = name


def copy_upload(src: Path, doc: Document, docs_dir: Path) -> None:
    if not src.is_file():
        raise FindocError("INVALID_INPUT", f"文件不存在：{src}")
    if src.stat().st_size > get_settings().max_file_bytes:
        raise FindocError("FILE_TOO_LARGE", f"{src.name} 超过 50MB 上限")
    tmp = docs_dir / f"{doc.id}.download"
    shutil.copyfile(src, tmp)
    head = tmp.read_bytes()[:HEAD_BYTES]
    kind = sniff(head, "", src.name)
    if kind is None and head.startswith(b"PK\x03\x04") and is_docx(tmp):
        kind = "docx"
    if kind is None and ext_type(src.name) == "md":
        kind = "md"
    if kind in (None, "html"):
        tmp.unlink(missing_ok=True)
        raise FindocError("UNSUPPORTED_FORMAT", f"不支持的文件类型：{src.name}")
    _finish(doc, tmp, kind, docs_dir)


def _finish(doc: Document, tmp: Path, kind: str, docs_dir: Path) -> None:
    dest = docs_dir / f"{doc.id}.{kind}"
    tmp.replace(dest)
    doc.type = kind  # type: ignore[assignment]
    doc.path = f"documents/{dest.name}"
    doc.size = dest.stat().st_size
    doc.status = "downloaded"
