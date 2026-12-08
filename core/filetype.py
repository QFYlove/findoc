from __future__ import annotations

import re
import zipfile
from pathlib import Path
from urllib.parse import unquote, urlparse

DOC_EXTENSIONS = {".pdf": "pdf", ".docx": "docx", ".doc": "doc", ".md": "md", ".markdown": "md"}


def ext_type(name: str) -> str | None:
    """按扩展名猜类型，只作为提示，最终以文件头为准。"""
    suffix = Path(urlparse(name).path).suffix.lower()
    return DOC_EXTENSIONS.get(suffix)


def filename_from_disposition(header: str | None) -> str | None:
    if not header:
        return None
    m = re.search(r"filename\*=(?:UTF-8'')?([^;]+)", header, re.I)
    if m:
        return unquote(m.group(1).strip().strip('"'))
    m = re.search(r'filename="?([^";]+)"?', header, re.I)
    if m:
        name = m.group(1).strip()
        # 部分国内网站把 UTF-8 文件名按 latin-1 塞进响应头
        try:
            return name.encode("latin-1").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            return name
    return None


def sniff(head: bytes, content_type: str = "", name: str = "") -> str | None:
    """根据文件头、Content-Type 和文件名判断类型。

    返回 pdf / docx / doc / md / html，无法判断返回 None。
    zip 文件头需要完整文件才能确认是否为 docx，这里只依据提示判断，下载后再用 is_docx 复核。
    """
    ct = (content_type or "").split(";")[0].strip().lower()
    hint = ext_type(name) if name else None
    if head.startswith(b"%PDF"):
        return "pdf"
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        return "doc"
    if head.startswith(b"PK\x03\x04"):
        if hint == "docx" or "wordprocessingml" in ct:
            return "docx"
        return None
    stripped = head.lstrip()[:200].lower()
    if ct in ("text/html", "application/xhtml+xml") or stripped.startswith((b"<!doctype html", b"<html")):
        return "html"
    if ct in ("text/markdown", "text/x-markdown") or (hint == "md" and _looks_like_text(head)):
        return "md"
    if ct == "application/pdf":
        # Content-Type 说是 PDF 但文件头不对，多半是被反爬页面替换了
        return None
    return None


def is_docx(path: Path) -> bool:
    try:
        with zipfile.ZipFile(path) as z:
            return "word/document.xml" in z.namelist()
    except zipfile.BadZipFile:
        return False


def _looks_like_text(head: bytes) -> bool:
    if b"\x00" in head:
        return False
    try:
        head.decode("utf-8")
        return True
    except UnicodeDecodeError:
        # 可能在多字节字符中间截断
        try:
            head[:-3].decode("utf-8")
            return True
        except UnicodeDecodeError:
            return False
