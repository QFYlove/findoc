"""L2：从静态 HTML 中提取文档链接。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import parse_qs, unquote, urljoin, urlparse

from selectolax.lexbor import LexborHTMLParser as HTMLParser
from selectolax.lexbor import LexborNode as Node

from ..filetype import ext_type

# 没有扩展名、但看起来是下载接口的链接
_DOWNLOAD_PATTERN = re.compile(
    r"(download|attachment|getfile|fileget|filedown|showfile|/attach/)|[?&](file_?id|attach_?id|fid)=", re.I
)
# 嵌在脚本或数据里的文档地址
_EMBEDDED_URL = re.compile(r"""["']((?:https?:\\?/\\?/|\\?/)[^"'\s<>]+?\.(?:pdf|docx|doc|md))["']""", re.I)
# PDF 预览器的 file 参数
_VIEWER_PARAMS = ("file", "url", "src", "path")


@dataclass
class Link:
    url: str
    title: str
    type: str
    context: str


def extract_links(html: str, base_url: str) -> list[Link]:
    tree = HTMLParser(html)
    base = base_url
    base_node = tree.css_first("base[href]")
    if base_node is not None:
        base = urljoin(base_url, base_node.attributes.get("href") or "")

    seen: dict[str, Link] = {}

    def add(raw: str | None, title: str, context: str) -> None:
        url = _resolve(raw, base)
        if url is None:
            return
        kind = ext_type(url)
        if kind is None:
            if not _DOWNLOAD_PATTERN.search(url):
                return
            kind = ext_type(title) or "unknown"
        title = _clean(title) or _filename(url)
        prev = seen.get(url)
        # 同一链接出现多次时（如标题链接和“下载”按钮），保留更长的标题
        if prev is None or len(title) > len(prev.title):
            seen[url] = Link(url=url, title=title, type=kind, context=_clean(context)[:160])

    for a in tree.css("a[href]"):
        href = a.attributes.get("href")
        add(_unwrap_viewer(href), _anchor_title(a), _context(a))

    for node in tree.css("iframe[src], embed[src], object[data]"):
        src = node.attributes.get("src") or node.attributes.get("data")
        add(_unwrap_viewer(src), node.attributes.get("title") or "", "")

    for m in _EMBEDDED_URL.finditer(html):
        raw = m.group(1).replace("\\/", "/")
        if _resolve(raw, base) not in seen:
            add(raw, "", "")

    return list(seen.values())


def extract_page_links(html: str, base_url: str) -> list[Link]:
    """提取指向普通网页的链接（非文档），供“列表页 → 详情页 → 文档”的情况跟进一跳。"""
    tree = HTMLParser(html)
    seen: dict[str, Link] = {}
    for a in tree.css("a[href]"):
        url = _resolve(a.attributes.get("href"), base_url)
        if url is None or ext_type(url) or _DOWNLOAD_PATTERN.search(url) or url == base_url:
            continue
        title = _clean(_anchor_title(a))
        if title and url not in seen:
            seen[url] = Link(url=url, title=title, type="html", context=_clean(_context(a))[:160])
    return list(seen.values())


def _resolve(raw: str | None, base: str) -> str | None:
    if not raw:
        return None
    raw = raw.strip()
    if raw.startswith(("#", "javascript:", "mailto:", "tel:", "data:")):
        return None
    url = urljoin(base, raw)
    if urlparse(url).scheme not in ("http", "https"):
        return None
    return url.split("#", 1)[0]


def _unwrap_viewer(href: str | None) -> str | None:
    """把 /pdfjs/viewer.html?file=/a/b.pdf 这类预览链接还原为文档地址。"""
    if not href or "?" not in href:
        return href
    qs = parse_qs(urlparse(href).query)
    for key in _VIEWER_PARAMS:
        for value in qs.get(key, []):
            value = unquote(value)
            if ext_type(value):
                return value
    return href


def _anchor_title(a: Node) -> str:
    text = a.text(separator=" ", strip=True)
    title = a.attributes.get("title") or ""
    # 只有“下载”“PDF”这类泛化文字时，优先用 title 属性
    if title and (len(text) <= 4 or len(title) > len(text)):
        return title
    return text


def _context(a: Node) -> str:
    """取所在列表项或表格行的文字，通常包含日期、公司名等信息。"""
    node = a.parent
    for _ in range(3):
        if node is None:
            break
        if node.tag in ("li", "tr", "dd", "p"):
            return node.text(separator=" ", strip=True)
        node = node.parent
    return a.parent.text(separator=" ", strip=True) if a.parent is not None else ""


def _filename(url: str) -> str:
    return unquote(urlparse(url).path.rsplit("/", 1)[-1]) or url


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()
