import pytest

from core.errors import FindocError
from core.parse import parse_document
from core.parse.pdf import extract_tables

from .conftest import make_docx, make_md, make_pdf


def test_parse_pdf(tmp_path):
    path = make_pdf(tmp_path / "a.pdf", ["第一页 年度报告", "营业收入 1,234.56 亿元"])
    doc = parse_document("d1", path, "pdf")
    assert [p.page for p in doc.pages] == [1, 2]
    assert "1,234.56" in doc.pages[1].text


def test_parse_scanned_pdf(tmp_path):
    path = make_pdf(tmp_path / "s.pdf", ["", "", "", "", "只有一页有字的扫描件封面"])
    with pytest.raises(FindocError) as e:
        parse_document("d1", path, "pdf")
    assert e.value.code == "SCANNED_PDF"


def test_parse_corrupt_pdf(tmp_path):
    path = tmp_path / "bad.pdf"
    path.write_bytes(b"%PDF-1.4 not really")
    with pytest.raises(FindocError) as e:
        parse_document("d1", path, "pdf")
    assert e.value.code == "UNSUPPORTED_FORMAT"


def test_extract_pdf_tables(tmp_path):
    import pymupdf

    path = tmp_path / "t.pdf"
    doc = pymupdf.open()
    page = doc.new_page()
    # 画一个 3×2 的带边框表格
    for i, (k, v) in enumerate([("项目", "金额"), ("营业收入", "100"), ("净利润", "20")]):
        y = 100 + i * 20
        page.draw_rect(pymupdf.Rect(72, y, 172, y + 20))
        page.draw_rect(pymupdf.Rect(172, y, 272, y + 20))
        page.insert_text((76, y + 14), k, fontname="china-s", fontsize=10)
        page.insert_text((176, y + 14), v, fontname="china-s", fontsize=10)
    doc.save(path)
    tables = extract_tables(path, [1])
    assert tables[1] and tables[1][0][1] == ["营业收入", "100"]


def test_parse_docx(tmp_path):
    doc = parse_document("d1", make_docx(tmp_path / "p.docx"), "docx")
    assert len(doc.pages) == 2  # 按一级标题切分
    assert doc.pages[0].tables[0][1] == ["销售服务费", "0.30%/年"]
    assert "销售服务费 | 0.30%/年" in doc.pages[0].text


def test_parse_md(tmp_path):
    doc = parse_document("d1", make_md(tmp_path / "n.md"), "md")
    assert len(doc.pages) == 2
    assert doc.pages[0].tables[0] == [["项目", "费率"], ["管理费", "0.50%"], ["托管费", "0.05%"]]


def test_parse_doc_unsupported(tmp_path):
    path = tmp_path / "old.doc"
    path.write_bytes(b"\xd0\xcf\x11\xe0")
    with pytest.raises(FindocError) as e:
        parse_document("d1", path, "doc")
    assert e.value.code == "UNSUPPORTED_FORMAT"
