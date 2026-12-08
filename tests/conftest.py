from __future__ import annotations

import functools
import http.server
import threading
from pathlib import Path

import pytest

SAMPLE_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>信息披露</title></head><body>
<ul class="list">
  <li><a href="/files/annual_2025.pdf">示例银行 2025 年年度报告</a><span>2026-03-28</span></li>
  <li><a href="/files/annual_2025_summary.pdf">示例银行 2025 年年度报告摘要</a><span>2026-03-28</span></li>
  <li><a href="/files/product.docx" title="稳享 90 天理财产品说明书">下载</a></li>
  <li><a href="/files/notes.md">费率说明</a></li>
  <li><a href="/files/old.doc">2019 年报（旧格式）</a></li>
  <li><a href="/about.html">关于我们</a></li>
</ul>
<iframe src="/pdfjs/web/viewer.html?file=%2Ffiles%2Fq3.pdf"></iframe>
<script>var data = {"url": "\\/files\\/embedded.pdf"};</script>
</body></html>
"""


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("FINDOC_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("FINDOC_LLM_MODE", "fake")
    monkeypatch.setenv("FINDOC_LLM_RECORD", "0")
    monkeypatch.setenv("FINDOC_RATE_LIMIT", "0")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "")
    # 默认关闭浏览器渲染，需要的测试自行打开
    monkeypatch.setenv("FINDOC_ENABLE_BROWSER", "0")


FILLER = "本页为测试用正文内容，用于保证页面有足够的文本层。"


def make_pdf(path: Path, pages: list[str]) -> Path:
    """生成测试 PDF。空字符串表示无文本页（模拟扫描件），其余页自动补足正文长度。"""
    import pymupdf

    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page()
        if text:
            page.insert_text((72, 72), text, fontname="china-s", fontsize=11)
            page.insert_text((72, 96), FILLER, fontname="china-s", fontsize=11)
    doc.save(path)
    doc.close()
    return path


def make_docx(path: Path) -> Path:
    import docx

    d = docx.Document()
    d.add_heading("第一节 产品概况", level=1)
    d.add_paragraph("本产品为固定收益类理财产品，期限 90 天。")
    t = d.add_table(rows=3, cols=2)
    for r, (k, v) in enumerate([("费用项目", "费率"), ("销售服务费", "0.30%/年"), ("托管费", "0.02%/年")]):
        t.cell(r, 0).text = k
        t.cell(r, 1).text = v
    d.add_heading("第二节 风险揭示", level=1)
    d.add_paragraph("理财非存款，投资须谨慎。")
    d.save(path)
    return path


def make_md(path: Path) -> Path:
    path.write_text(
        "# 费率说明\n\n以下为年化费率。\n\n| 项目 | 费率 |\n| --- | --- |\n| 管理费 | 0.50% |\n| 托管费 | 0.05% |\n\n"
        "## 其他\n\n起购金额 1 元。\n",
        "utf-8",
    )
    return path


@pytest.fixture
def site(tmp_path, monkeypatch):
    """在本地起一个静态网站，模拟金融机构官网。测试中放开内网地址限制。"""
    root = tmp_path / "site"
    files = root / "files"
    files.mkdir(parents=True)
    (root / "index.html").write_text(SAMPLE_HTML, "utf-8")
    (root / "empty.html").write_text("<html><body><p>没有文档</p></body></html>", "utf-8")
    # 列表页只链接到详情页，PDF 在详情页里（国内金融机构官网的常见结构）
    (root / "list.html").write_text(
        '<ul><li><a href="/detail/1.html" title="2025年年度报告（A股）">2025年年度报告（A股）</a></li>'
        '<li><a href="/detail/2.html">2025年第三季度报告</a></li>'
        '<li><a href="/about.html">联系我们</a></li></ul>', "utf-8")
    (root / "detail").mkdir()
    (root / "detail" / "1.html").write_text(
        '<a href="/files/annual_2025.pdf">示例银行股份有限公司2025年年度报告.pdf</a>', "utf-8")
    (root / "detail" / "2.html").write_text('<a href="/files/q3.pdf">P020251028.pdf</a>', "utf-8")
    # 首页离文档较远：首页 → 投资者关系 → 定期报告列表 → 详情页 → PDF
    (root / "home.html").write_text(
        '<nav><a href="/ir.html">投资者关系</a><a href="/jobs.html">人才招聘</a></nav>', "utf-8")
    (root / "ir.html").write_text('<a href="/list.html">定期报告</a><a href="/contact.html">联系我们</a>', "utf-8")
    # JS 动态页面：链接由脚本拼接后插入（静态解析看不到），另有一个接口返回文档地址
    (root / "spa.html").write_text(
        '<html><head><meta charset="utf-8"></head><body><div id="root"></div><script>'
        'const a=document.createElement("a");a.href="/files/annual_2025"+".p"+"df";a.textContent="2025年年度报告";'
        'document.getElementById("root").appendChild(a);'
        'fetch("/api/list.json").then(r=>r.json());'
        '</script></body></html>', "utf-8")
    (root / "api").mkdir()
    (root / "api" / "list.json").write_text('{"data":[{"title":"三季报","fileUrl":"\\/files\\/q3.pdf"}]}', "utf-8")
    make_pdf(files / "annual_2025.pdf", ["示例银行 2025 年年度报告", "营业收入 1,234.56 亿元，同比增长 8.2%"])
    make_pdf(files / "annual_2025_summary.pdf", ["年度报告摘要"])
    make_pdf(files / "q3.pdf", ["2025 年第三季度报告"])
    make_pdf(files / "scanned.pdf", ["", "", ""])
    make_docx(files / "product.docx")
    make_md(files / "notes.md")
    (files / "old.doc").write_bytes(b"\xd0\xcf\x11\xe0" + b"\x00" * 100)

    import core.net

    monkeypatch.setattr(core.net, "check_url", lambda url: None)

    handler = functools.partial(_QuietHandler, directory=str(root))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    extensions_map = {
        **http.server.SimpleHTTPRequestHandler.extensions_map,
        ".md": "text/markdown",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    }

    def log_message(self, *args):
        pass
