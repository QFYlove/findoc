"""从任意链接发现文档。

按成本从低到高逐层尝试：
- L1 直链识别：链接本身就是文档
- L2 静态解析：页面 HTML 中的文档链接；文档太少时跟进一跳详情页（列表页 → 详情页 → PDF）
- L3 浏览器渲染：静态 HTML 中几乎没有内容时，用无头浏览器渲染，并捕获网络请求中的文档地址
- L4 有限爬取：仍然没有结果时，沿“投资者关系 / 信息披露 / 定期报告”等导航链接在同站内最多走 2 层
- L5 AI 排序：见 rank.py

所有网页请求共享一个预算（最多 30 个页面、6 次浏览器渲染），避免在一个网站上耗时过长。
"""

from __future__ import annotations

import re
from collections import deque
from dataclasses import dataclass
from urllib.parse import unquote, urlparse

from ..errors import FindocError
from ..filetype import ext_type, filename_from_disposition, sniff
from ..models import Candidate
from ..net import HEAD_BYTES, Fetched, Http, decode_html
from .render import Renderer
from .static import Link, extract_links, extract_page_links

MAX_CANDIDATES = 200
DOC_TYPES = ("pdf", "docx", "doc", "md")
FOLLOW_LIMIT = 10  # 每个页面最多跟进的详情页数
FOLLOW_WHEN_FEWER = 3  # 页面上的文档链接少于这个数时才跟进
MAX_PAGES = 30  # 每个输入链接最多访问的网页数
MAX_RENDERS = 6  # 每个输入链接最多渲染的网页数
CRAWL_DEPTH = 2
CRAWL_ENOUGH = 10  # 爬取阶段找到这么多文档就停止

# 详情页链接的文字通常是文档标题
_REPORT_WORDS = re.compile(r"报告|年报|季报|公告|说明书|招募|披露|合同|费率|财务|提示|report", re.I)
# 导航链接：通往文档列表页的栏目
_NAV_WORDS = re.compile(
    r"投资者|信息披露|定期报告|财务报告|业绩|公告|年报|说明书|理财|基金|产品|下载|报告|investor|disclosure|report", re.I)
_NAV_PRIORITY = ("定期报告", "财务报告", "信息披露", "投资者关系", "公告", "年报")
# 典型的前端单页应用挂载点
_SPA_ROOT = re.compile(r"""<div[^>]+id=["'](root|app|__next|__nuxt)["'][^>]*>\s*</div>""", re.I)


@dataclass
class Loaded:
    url: str
    html: str
    docs: list[Link]
    rendered: bool


def discover_urls(urls: list[str], goal: str = "") -> tuple[list[Candidate], list[dict]]:
    """返回候选文档和逐个链接的错误 / 提示。候选 id 为 c1、c2……"""
    found: dict[str, Candidate] = {}
    errors: list[dict] = []
    with Http() as http, Renderer() as renderer:
        for url in urls:
            d = _Discoverer(http, renderer, goal)
            try:
                for c in d.run(url.strip()):
                    if c.url not in found and len(found) < MAX_CANDIDATES:
                        found[c.url] = c
            except FindocError as e:
                errors.append({"url": url, **e.to_dict()})
            if d.render_skipped and renderer.unavailable_reason:
                errors.append({"url": url, "code": "BROWSER_UNAVAILABLE", "message": renderer.unavailable_reason,
                               "suggestion": "安装 Playwright 和 Chromium 后可处理 JS 动态页面"})
    candidates = list(found.values())
    for i, c in enumerate(candidates, 1):
        c.id = f"c{i}"
    return candidates, errors


class _Discoverer:
    def __init__(self, http: Http, renderer: Renderer, goal: str):
        self.http = http
        self.renderer = renderer
        self.goal = goal
        self.pages_left = MAX_PAGES
        self.renders_left = MAX_RENDERS
        self.render_skipped = False  # 需要渲染但浏览器不可用
        self.visited: set[str] = set()

    def run(self, url: str) -> list[Candidate]:
        fetched = self.http.get(url)
        name = filename_from_disposition(fetched.disposition) or fetched.url
        kind = sniff(fetched.body[:HEAD_BYTES], fetched.content_type, name)

        if kind in DOC_TYPES:
            title = filename_from_disposition(fetched.disposition) or _basename(fetched.url)
            return [Candidate(id="", url=fetched.url, title=title, type=kind, source_url=url, layer="direct")]
        if kind != "html":
            raise FindocError("UNSUPPORTED_FORMAT", f"无法识别的内容类型（{fetched.content_type or '未知'}）：{url}")

        start = self._load(url, fetched)
        assert start is not None
        result = self._candidates(start, url, "render" if start.rendered else "static")
        if len(result) < FOLLOW_WHEN_FEWER:
            result += self._follow(start)
        if not result:
            result = self._crawl(start)
        if not result:
            suggestion = "换一个更具体的页面链接（如定期报告列表页），或直接上传文档"
            if self.render_skipped:
                suggestion = "该页面可能由 JS 动态加载，但浏览器渲染不可用；" + suggestion
            raise FindocError("NO_DOCUMENT_FOUND", f"没有找到文档：{url}", suggestion)
        return result

    # ---------- 加载页面（静态优先，必要时渲染）----------

    def _load(self, url: str, fetched: Fetched | None = None) -> Loaded | None:
        if url in self.visited or self.pages_left <= 0:
            return None
        self.visited.add(url)
        self.pages_left -= 1
        if fetched is None:
            try:
                fetched = self.http.get(url)
            except FindocError:
                return None
            if sniff(fetched.body[:HEAD_BYTES], fetched.content_type, fetched.url) != "html":
                return None
        self.visited.add(fetched.url)
        html = decode_html(fetched.body, fetched.content_type)
        loaded = Loaded(fetched.url, html, extract_links(html, fetched.url), rendered=False)
        if self._needs_render(loaded):
            loaded = self._render(loaded) or loaded
        return loaded

    def _needs_render(self, page: Loaded) -> bool:
        if len(page.docs) >= FOLLOW_WHEN_FEWER:
            return False
        report_links = [l for l in extract_page_links(page.html, page.url) if _REPORT_WORDS.search(l.title)]
        return len(report_links) < FOLLOW_WHEN_FEWER or bool(_SPA_ROOT.search(page.html))

    def _render(self, page: Loaded) -> Loaded | None:
        if self.renders_left <= 0:
            return None
        if not self.renderer.available:
            self.render_skipped = True
            return None
        self.renders_left -= 1
        try:
            self.http.prepare(page.url)  # robots.txt + 限速
            r = self.renderer.render(page.url)
        except FindocError:
            return None
        except Exception:  # 浏览器超时、页面崩溃等，按静态结果继续
            return None
        docs = extract_links(r.html, r.url)
        known = {d.url for d in docs}
        for u in r.captured:
            if u not in known:
                docs.append(Link(url=u, title=_basename(u), type=ext_type(u) or "unknown", context=""))
                known.add(u)
        self.visited.add(r.url)
        return Loaded(r.url, r.html, docs, rendered=True)

    # ---------- 各层 ----------

    def _candidates(self, page: Loaded, source: str, layer: str) -> list[Candidate]:
        return [Candidate(id="", url=l.url, title=l.title, type=l.type, source_url=source, layer=layer,
                          context=l.context) for l in page.docs]

    def _follow(self, page: Loaded, empty: list[Loaded] | None = None) -> list[Candidate]:
        """很多金融机构官网的列表页只链接到详情页，PDF 在详情页里。挑出像文档标题的同站链接跟进一跳。

        跟进后没有文档的页面（通常是下一级栏目页）放入 empty，供爬取阶段继续深入。
        """
        from .rank import text_score

        site = _site(page.url)
        details = [l for l in extract_page_links(page.html, page.url)
                   if _site(l.url) == site and _REPORT_WORDS.search(l.title) and l.url not in self.visited]
        # 稳定排序：分数相同时保持页面顺序（列表页一般按时间倒序）
        details = sorted(details, key=lambda l: text_score(l.title, self.goal), reverse=True)[:FOLLOW_LIMIT]

        result: list[Candidate] = []
        for d in details:
            loaded = self._load(d.url)
            if loaded is None:
                continue
            if not loaded.docs and empty is not None:
                empty.append(loaded)
            for l in loaded.docs:
                result.append(Candidate(id="", url=l.url, title=_pick_title(l.title, d.title), type=l.type,
                                        source_url=d.url, layer="follow", context=d.context or d.title))
        return result

    def _crawl(self, start: Loaded) -> list[Candidate]:
        """沿导航链接在同站内广度优先爬取，深度不超过 CRAWL_DEPTH。"""
        site = _site(start.url)
        # 队列元素：(链接, 深度, 已加载的页面)
        queue: deque[tuple[Link, int, Loaded | None]] = deque(
            (l, 1, None) for l in self._nav_links(start, site))
        result: list[Candidate] = []
        while queue and len(result) < CRAWL_ENOUGH:
            link, depth, page = queue.popleft()
            if page is None:
                page = self._load(link.url)
                if page is None:
                    continue
            found = self._candidates(page, page.url, "crawl")
            empty: list[Loaded] = []
            if len(found) < FOLLOW_WHEN_FEWER:
                found += self._follow(page, empty)
            for c in found:
                c.layer = "crawl"
                c.context = c.context or link.title
            result += found
            if depth < CRAWL_DEPTH:
                queue.extend((Link(p.url, link.title, "html", ""), depth + 1, p) for p in empty)
                queue.extend((l, depth + 1, None) for l in self._nav_links(page, site))
        return result

    def _nav_links(self, page: Loaded, site: str) -> list[Link]:
        links = [l for l in extract_page_links(page.html, page.url)
                 if _site(l.url) == site and l.url not in self.visited and _NAV_WORDS.search(l.title)
                 and len(l.title) <= 20]  # 导航栏目名较短，长标题多为新闻
        return sorted(links, key=lambda l: sum(k in l.title for k in _NAV_PRIORITY), reverse=True)[:FOLLOW_LIMIT]


def _pick_title(link_title: str, detail_title: str) -> str:
    """详情页里的链接文字可能是“下载”、无意义的文件名，也可能是带公司名的完整标题。"""
    t = re.sub(r"\.(pdf|docx?|md)$", "", link_title, flags=re.I).strip()
    if len(t) <= 4 or re.fullmatch(r"[A-Za-z0-9_\-.%]+", t):
        return detail_title
    return t if len(t) >= len(detail_title) else detail_title


def _site(url: str) -> str:
    """粗略取可注册域名（最后两段），boc.cn 与 www.boc.cn 视为同站。"""
    host = (urlparse(url).hostname or "").lower()
    parts = host.split(".")
    return ".".join(parts[-3:] if len(parts) >= 3 and parts[-2] in ("com", "net", "org", "gov", "edu") else parts[-2:])


def _basename(url: str) -> str:
    return unquote(urlparse(url).path.rsplit("/", 1)[-1]) or url
