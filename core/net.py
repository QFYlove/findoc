from __future__ import annotations

import ipaddress
import re
import socket
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import httpx

from .config import get_settings
from .errors import FindocError

USER_AGENT = "Mozilla/5.0 (compatible; findoc/0.1; document research tool)"
HEAD_BYTES = 8192


@dataclass
class Fetched:
    url: str  # 跟随跳转后的最终地址
    content_type: str
    disposition: str | None
    body: bytes
    complete: bool  # body 是否为完整内容（文档类型只读取了文件头）


def check_url(url: str) -> None:
    """只允许公网 http/https 地址，防止 SSRF。每次请求（包括跳转）都会检查。"""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise FindocError("INVALID_URL", f"不支持的链接：{url}")
    try:
        infos = socket.getaddrinfo(parsed.hostname, parsed.port or 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        raise FindocError("NETWORK_ERROR", f"无法解析域名：{parsed.hostname}")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            raise FindocError("INVALID_URL", f"拒绝访问内网地址：{parsed.hostname}")


class Http:
    def __init__(self) -> None:
        self.settings = get_settings()
        self.client = httpx.Client(
            headers={"User-Agent": USER_AGENT, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.5"},
            timeout=httpx.Timeout(30.0, connect=10.0),
            follow_redirects=True,
            max_redirects=5,
            event_hooks={"request": [lambda req: check_url(str(req.url))]},
        )
        self._robots: dict[str, RobotFileParser | None] = {}
        self._last_hit: dict[str, float] = {}

    def close(self) -> None:
        self.client.close()

    def __enter__(self) -> "Http":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ---------- 礼貌访问 ----------

    def _allowed(self, url: str) -> bool:
        p = urlparse(url)
        origin = f"{p.scheme}://{p.netloc}"
        if origin not in self._robots:
            rp: RobotFileParser | None = None
            try:
                self._throttle(p.netloc)
                r = self.client.get(origin + "/robots.txt", timeout=10.0)
                if r.status_code == 200 and "text/plain" in r.headers.get("content-type", "text/plain"):
                    rp = RobotFileParser()
                    rp.parse(r.text.splitlines())
            except (httpx.HTTPError, FindocError):
                rp = None  # 取不到 robots.txt 视为允许
            self._robots[origin] = rp
        rp = self._robots[origin]
        return rp is None or rp.can_fetch(USER_AGENT, url)

    def _throttle(self, host: str) -> None:
        last = self._last_hit.get(host)
        if last is not None:
            wait = self.settings.rate_limit - (time.monotonic() - last)
            if wait > 0:
                time.sleep(wait)
        self._last_hit[host] = time.monotonic()

    def prepare(self, url: str) -> None:
        check_url(url)
        if not self._allowed(url):
            raise FindocError("BLOCKED_BY_SITE", f"robots.txt 不允许访问：{url}")
        self._throttle(urlparse(url).netloc)

    # ---------- 请求 ----------

    def get(self, url: str) -> Fetched:
        """获取页面。HTML 读取完整内容（有上限），其他类型只读文件头用于判断类型。"""
        from .filetype import sniff

        self.prepare(url)
        try:
            with self.client.stream("GET", url) as r:
                _raise_for_status(r, url)
                ct = r.headers.get("content-type", "")
                chunks: list[bytes] = []
                size = 0
                complete = True
                for chunk in r.iter_bytes():
                    chunks.append(chunk)
                    size += len(chunk)
                    if size >= HEAD_BYTES and sniff(b"".join(chunks)[:HEAD_BYTES], ct) != "html":
                        complete = False
                        break
                    if size > self.settings.max_html_bytes:
                        complete = False
                        break
                return Fetched(str(r.url), ct, r.headers.get("content-disposition"), b"".join(chunks), complete)
        except httpx.HTTPError as e:
            raise FindocError("NETWORK_ERROR", f"访问失败：{url}（{type(e).__name__}）")

    def download(self, url: str, dest: Path) -> Fetched:
        """下载到 dest，超过大小上限时中止。返回的 body 只包含文件头。"""
        self.prepare(url)
        limit = self.settings.max_file_bytes
        tmp = dest.with_suffix(".part")
        try:
            with self.client.stream("GET", url) as r:
                _raise_for_status(r, url)
                declared = int(r.headers.get("content-length") or 0)
                if declared > limit:
                    raise FindocError("FILE_TOO_LARGE", f"文件大小 {declared // 1024 // 1024}MB 超过上限")
                size = 0
                head = b""
                with tmp.open("wb") as f:
                    for chunk in r.iter_bytes():
                        size += len(chunk)
                        if size > limit:
                            raise FindocError("FILE_TOO_LARGE", "文件大小超过 50MB 上限")
                        if len(head) < HEAD_BYTES:
                            head += chunk[: HEAD_BYTES - len(head)]
                        f.write(chunk)
                tmp.replace(dest)
                return Fetched(str(r.url), r.headers.get("content-type", ""), r.headers.get("content-disposition"), head, True)
        except httpx.HTTPError as e:
            raise FindocError("NETWORK_ERROR", f"下载失败：{url}（{type(e).__name__}）")
        finally:
            tmp.unlink(missing_ok=True)


def _raise_for_status(r: httpx.Response, url: str) -> None:
    if r.status_code in (401, 403, 407, 429):
        raise FindocError("BLOCKED_BY_SITE", f"网站拒绝访问（HTTP {r.status_code}）：{url}")
    if r.status_code >= 400:
        raise FindocError("NETWORK_ERROR", f"HTTP {r.status_code}：{url}")


_META_CHARSET = re.compile(rb"""<meta[^>]+charset=["']?([\w-]+)""", re.I)


def decode_html(body: bytes, content_type: str) -> str:
    """按 Content-Type → meta 标签 → UTF-8 的顺序确定编码。国内不少网站仍是 GBK。"""
    charset = None
    m = re.search(r"charset=([\w-]+)", content_type or "", re.I)
    if m:
        charset = m.group(1)
    else:
        m2 = _META_CHARSET.search(body[:4096])
        if m2:
            charset = m2.group(1).decode("ascii", "ignore")
    if charset and charset.lower() in ("gb2312", "gbk"):
        charset = "gb18030"  # gb18030 是超集，避免生僻字解码失败
    for enc in (charset, "utf-8", "gb18030"):
        if not enc:
            continue
        try:
            return body.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return body.decode("utf-8", errors="replace")
