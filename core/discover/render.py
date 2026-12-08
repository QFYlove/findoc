"""L3：用无头浏览器渲染 JS 页面，并监听网络请求，捕获接口返回的文档地址。

Playwright 为可选依赖。浏览器按以下顺序查找，找不到时跳过本层：
1. FINDOC_BROWSER_PATH 指定的可执行文件
2. 当前 Playwright 版本自带的 Chromium
3. 系统安装的 Chrome / Edge
4. ms-playwright 缓存目录中较旧版本的 Chromium（版本略旧通常也能用）
"""

from __future__ import annotations

import ipaddress
import os
import re
import socket
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

from ..filetype import ext_type
from ..net import USER_AGENT

NAV_TIMEOUT_MS = 30_000
IDLE_TIMEOUT_MS = 8_000
_BLOCKED_RESOURCES = {"image", "media", "font", "stylesheet"}
_DOC_CT = ("application/pdf", "application/msword", "wordprocessingml", "text/markdown")
_URL_IN_TEXT = re.compile(r"""(?:https?:)?(?:\\?/){1,2}[^"'\s<>]+?\.(?:pdf|docx|doc|md)\b""", re.I)


@dataclass
class Rendered:
    url: str
    html: str
    captured: list[str] = field(default_factory=list)  # 网络请求中发现的文档地址


class Renderer:
    """一次 discover 内共用一个浏览器实例。"""

    def __init__(self) -> None:
        self._pw = None
        self._browser = None
        self.unavailable_reason: str | None = None
        self._host_ok: dict[str, bool] = {}

    @property
    def available(self) -> bool:
        if self._browser is None and self.unavailable_reason is None:
            self._start()
        return self._browser is not None

    def _start(self) -> None:
        if os.getenv("FINDOC_ENABLE_BROWSER", "auto").lower() in ("0", "false", "no"):
            self.unavailable_reason = "已通过 FINDOC_ENABLE_BROWSER 关闭浏览器渲染"
            return
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self.unavailable_reason = "未安装 Playwright，已跳过 JS 页面渲染"
            return
        self._pw = sync_playwright().start()
        for kwargs in _launch_options(self._pw.chromium.executable_path):
            try:
                self._browser = self._pw.chromium.launch(headless=True, **kwargs)
                return
            except Exception:  # 浏览器不存在或版本不兼容，换下一个
                continue
        self.close()
        self.unavailable_reason = "找不到可用的 Chromium，已跳过 JS 页面渲染"

    def close(self) -> None:
        if self._browser is not None:
            self._browser.close()
            self._browser = None
        if self._pw is not None:
            self._pw.stop()
            self._pw = None

    def render(self, url: str) -> Rendered:
        assert self._browser is not None
        context = self._browser.new_context(user_agent=USER_AGENT, locale="zh-CN", accept_downloads=False)
        page = context.new_page()
        captured: list[str] = []
        text_responses = []

        def route(r):
            req = r.request
            if req.resource_type in _BLOCKED_RESOURCES or not self._public(req.url):
                return r.abort()
            return r.continue_()

        def on_response(resp):
            ct = (resp.headers.get("content-type") or "").lower()
            disposition = (resp.headers.get("content-disposition") or "").lower()
            if any(t in ct for t in _DOC_CT) or ext_type(resp.url) or "attachment" in disposition:
                captured.append(resp.url)
            elif resp.request.resource_type in ("xhr", "fetch") and ("json" in ct or "text" in ct):
                text_responses.append(resp)

        page.route("**/*", route)
        page.on("response", on_response)
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
            try:
                page.wait_for_load_state("networkidle", timeout=IDLE_TIMEOUT_MS)
            except Exception:
                pass  # 有轮询请求的页面不会进入 networkidle，按已加载内容处理
            html = page.content()
            final_url = page.url
            # 接口返回的 JSON 里常直接包含文档地址
            for resp in text_responses[:50]:
                try:
                    body = resp.text()[:500_000]
                except Exception:
                    continue
                for m in _URL_IN_TEXT.finditer(body):
                    captured.append(_absolute(m.group(0).replace("\\/", "/"), resp.url))
        finally:
            context.close()
        return Rendered(url=final_url, html=html, captured=list(dict.fromkeys(captured)))

    def _public(self, url: str) -> bool:
        """浏览器发出的每个请求都检查目标地址，防止页面脚本访问内网（SSRF）。"""
        p = urlparse(url)
        if p.scheme in ("data", "blob", "about"):
            return True
        if p.scheme not in ("http", "https") or not p.hostname:
            return False
        host = p.hostname
        if host not in self._host_ok:
            try:
                infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
                self._host_ok[host] = all(ipaddress.ip_address(i[4][0]).is_global for i in infos)
            except (socket.gaierror, ValueError):
                self._host_ok[host] = False
        return self._host_ok[host]

    def __enter__(self) -> "Renderer":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def _launch_options(default_path: str) -> list[dict]:
    options: list[dict] = []
    custom = os.getenv("FINDOC_BROWSER_PATH")
    if custom:
        options.append({"executable_path": custom})
    if Path(default_path).exists():
        options.append({})
    options += [{"channel": "chrome"}, {"channel": "msedge"}]
    options += [{"executable_path": str(p)} for p in _cached_browsers()]
    return options


def _cached_browsers() -> list[Path]:
    """ms-playwright 缓存中已有的旧版 Chromium，按版本号从新到旧。"""
    base = Path(os.getenv("PLAYWRIGHT_BROWSERS_PATH") or Path.home() / "Library/Caches/ms-playwright")
    if not base.exists():
        base = Path.home() / ".cache/ms-playwright"  # Linux
    found: list[tuple[int, Path]] = []
    patterns = (
        "chromium_headless_shell-*/chrome-headless-shell-*/chrome-headless-shell",
        "chromium-*/chrome-mac*/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
        "chromium-*/chrome-mac*/Chromium.app/Contents/MacOS/Chromium",
        "chromium-*/chrome-linux*/chrome",
    )
    for pattern in patterns:
        for p in base.glob(pattern):
            top = p.relative_to(base).parts[0]  # 如 chromium-1243
            if (base / top / "INSTALLATION_COMPLETE").exists():
                found.append((int(top.rsplit("-", 1)[1]), p))
    return [p for _, p in sorted(found, reverse=True)]


def _absolute(raw: str, base: str) -> str:
    from urllib.parse import urljoin

    return urljoin(base, raw)
