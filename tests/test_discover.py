from core.discover.static import extract_links
from core.filetype import filename_from_disposition, sniff
from core.net import decode_html

from .conftest import SAMPLE_HTML

BASE = "https://bank.example.com/ir/index.html"


def test_sniff_by_magic_bytes():
    assert sniff(b"%PDF-1.7 ...", "application/octet-stream") == "pdf"
    assert sniff(b"\xd0\xcf\x11\xe0....", "") == "doc"
    assert sniff(b"PK\x03\x04....", "", "a.docx") == "docx"
    assert sniff(b"PK\x03\x04....", "application/zip", "a.zip") is None
    assert sniff(b"  <!DOCTYPE html><html>", "") == "html"
    assert sniff("# 标题\n正文".encode(), "text/plain", "readme.md") == "md"


def test_sniff_rejects_fake_pdf():
    # Content-Type 声称是 PDF，实际返回的是拦截页
    assert sniff(b"<html>access denied</html>", "application/pdf") == "html"
    assert sniff(b"garbage", "application/pdf") is None


def test_disposition_filename():
    assert filename_from_disposition("attachment; filename*=UTF-8''%E5%B9%B4%E6%8A%A5.pdf") == "年报.pdf"
    latin = "年报.pdf".encode("utf-8").decode("latin-1")
    assert filename_from_disposition(f'attachment; filename="{latin}"') == "年报.pdf"


def test_extract_links():
    links = {l.url: l for l in extract_links(SAMPLE_HTML, BASE)}
    host = "https://bank.example.com"
    assert links[f"{host}/files/annual_2025.pdf"].title == "示例银行 2025 年年度报告"
    assert "2026-03-28" in links[f"{host}/files/annual_2025.pdf"].context
    # “下载”这类泛化文字时取 title 属性
    assert links[f"{host}/files/product.docx"].title == "稳享 90 天理财产品说明书"
    assert links[f"{host}/files/product.docx"].type == "docx"
    assert links[f"{host}/files/old.doc"].type == "doc"
    # PDF 预览器与脚本内嵌地址
    assert f"{host}/files/q3.pdf" in links
    assert f"{host}/files/embedded.pdf" in links
    assert f"{host}/about.html" not in links


def test_extract_download_pattern_links():
    html = '<a href="/common/download.do?fileId=123">2025年年度报告.pdf</a><a href="/news?id=5">新闻</a>'
    links = extract_links(html, BASE)
    assert len(links) == 1
    assert links[0].type == "pdf"  # 从链接文字推断


def test_decode_gbk_page():
    body = '<html><head><meta charset="gb2312"></head><body>年度报告</body></html>'.encode("gbk")
    assert "年度报告" in decode_html(body, "text/html")
