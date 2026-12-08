import pytest

from core import steps
from core.models import Document, FieldSpec, Page, ParsedDocument, Record, RuleSpec, Schema
from core.schema import validate_schema
from core.validate import validate

from .conftest import make_pdf


def _schema(**kw):
    return Schema(doc_type="测试", fields=[
        FieldSpec(key="revenue", name="营业收入", type="money", unit="亿元"),
        FieldSpec(key="profit", name="净利润", type="money", unit="亿元"),
        FieldSpec(key="fee", name="管理费率", type="percent", unit="%", min=0, max=10, required=False),
    ], **kw)


def _rec(doc, field, raw, value, quote, page=1, conf=0.9, **kw):
    return Record(id=f"{doc}.{field}", doc_id=doc, field=field, raw_value=raw, value=value, unit="亿元",
                  quote=quote, page=page, confidence=conf, **kw)


def _parsed(doc_id, *texts):
    return ParsedDocument(doc_id=doc_id, type="pdf", pages=[Page(page=i + 1, text=t) for i, t in enumerate(texts)])


def _docs(*ids):
    return [Document(id=i, title=f"文档{i}", origin="upload") for i in ids]


def codes(issues, record_id=None):
    return sorted(i.code for i in issues if record_id is None or i.record_id == record_id)


def test_quote_checks():
    parsed = {"d1": _parsed("d1", "封面", "营业收入        1,234.56   亿元\n净利润  200 亿元")}
    records = [
        # 引用在第 2 页，模型写错成第 1 页：通过，并修正页码
        _rec("d1", "revenue", "1,234.56", 1234.56, "营业收入 1,234.56 亿元", page=1),
        # 编造的引用
        _rec("d1", "profit", "350", 350, "净利润 350 亿元，同比大增"),
        _rec("d1", "fee", "12", 12, "", conf=0.5),
    ]
    issues = validate(_schema(), records, _docs("d1"), parsed)
    assert codes(issues, "d1.revenue") == []
    assert records[0].page == 2
    assert codes(issues, "d1.profit") == ["QUOTE_NOT_FOUND"]
    assert codes(issues, "d1.fee") == ["LOW_CONFIDENCE", "OUT_OF_RANGE", "QUOTE_MISSING"]
    assert records[1].status == "flagged" and records[0].status == "ok"


def test_value_not_in_quote():
    parsed = {"d1": _parsed("d1", "营业收入 1,234.56 亿元 净利润 200 亿元")}
    records = [_rec("d1", "revenue", "1,999", 1999, "营业收入 1,234.56 亿元")]
    assert codes(validate(_schema(), records, _docs("d1"), parsed)) == ["VALUE_NOT_IN_QUOTE"]


def test_outlier_and_rules():
    text = "营业收入 100 亿元 净利润 20 亿元 营业收入 0.01 亿元 净利润 30 亿元"
    parsed = {d: _parsed(d, text) for d in ("d1", "d2", "d3")}
    records = [
        _rec("d1", "revenue", "100", 100, "营业收入 100 亿元"), _rec("d1", "profit", "20", 20, "净利润 20 亿元"),
        _rec("d2", "revenue", "100", 100, "营业收入 100 亿元"), _rec("d2", "profit", "20", 20, "净利润 20 亿元"),
        _rec("d3", "revenue", "0.01", 0.01, "营业收入 0.01 亿元"), _rec("d3", "profit", "30", 30, "净利润 30 亿元"),
    ]
    schema = _schema(rules=[RuleSpec(expr="profit <= revenue", tolerance=0)])
    issues = validate(schema, records, _docs("d1", "d2", "d3"), parsed)
    assert codes(issues, "d3.revenue") == ["CROSS_DOC_OUTLIER"]
    rule = [i for i in issues if i.code == "RULE_VIOLATION"]
    assert len(rule) == 1 and rule[0].doc_id == "d3" and "净利润 <= 营业收入" in rule[0].message


def test_validate_schema_drops_bad_parts():
    schema, warnings = validate_schema({
        "doc_type": "年报", "consistent": False, "note": "一份是基金合同",
        "fields": [
            {"key": "revenue", "name": "营业收入", "type": "money", "unit": "人民币亿元"},
            {"key": "Bad Key", "name": "x", "type": "money"},
            {"key": "revenue", "name": "重复", "type": "money"},
            {"key": "fee", "name": "费率", "type": "percent", "unit": "百分比", "min": None},
        ],
        "rules": [{"expr": "revenue = __import__"}, {"expr": "fee <= 10"}],
    })
    assert [f.key for f in schema.fields] == ["revenue", "fee"]
    assert schema.fields[0].unit == "亿元" and schema.fields[1].unit == "%"
    assert [r.expr for r in schema.rules] == ["fee <= 10"]
    assert warnings[0].startswith("文档类型不一致")
    assert len(warnings) == 4


def _uploaded_run(tmp_path, goal="对比营业收入"):
    a = make_pdf(tmp_path / "a.pdf", ["甲银行 2025 年年度报告", "营业收入 1,234.56 亿元 净利润 200 亿元"])
    b = make_pdf(tmp_path / "b.pdf", ["乙银行 2025 年年度报告", "营业收入 1,100 亿元"])
    run_id = steps.new_run(goal)["run_id"]
    assert steps.upload(run_id, [str(a), str(b)])["ok"]
    assert steps.parse(run_id)["ok"]
    return run_id


def test_m2_flow_to_review(tmp_path):
    run_id = _uploaded_run(tmp_path)

    env = steps.propose_schema(run_id)
    assert env["ok"], env["error"]
    assert env["state"] == "schema_proposed"
    assert env["next_actions"][0] == f"findoc schema confirm {run_id}"
    assert steps.extract(run_id)["error"]["code"] == "INVALID_STATE"  # 未确认字段不能提取

    env = steps.confirm_schema(run_id, by="agent")
    assert env["ok"] and env["state"] == "schema_confirmed"

    env = steps.extract(run_id)
    assert env["ok"], env["error"]
    assert env["state"] == "needs_review"
    assert env["data"]["found"] == 3  # 两份营业收入 + 一份净利润

    env = steps.list_issues(run_id)
    issues = env["data"]["issues"]
    missing = next(i for i in issues if i["code"] == "MISSING_REQUIRED")
    assert missing["record"]["name"] == "净利润"

    # 只有警告，没有错误：可以批量确认
    assert env["data"]["counts"]["error"] == 0
    env = steps.resolve(run_id, None, "accept", note="已核对", by="agent", all_warnings=True)
    assert env["ok"] and env["state"] == "reviewed"
    assert steps.status(run_id)["data"]["decisions"][-1]["point"] == "review"


def test_resolve_edit_and_discard(tmp_path):
    import json

    run_id = _uploaded_run(tmp_path)
    steps.propose_schema(run_id)
    steps.confirm_schema(run_id)
    steps.extract(run_id)
    from core.run import Run

    run = Run.load(run_id)
    # 人为制造一个错误级问题，模拟模型编造引用
    records = run.read_json("records.json")
    rec = next(r for r in records if r["id"] == "d2.operating_revenue")
    issues = run.read_json("issues.json")
    issues.append({"id": "i99", "record_id": "d2.operating_revenue", "doc_id": "d2", "code": "QUOTE_NOT_FOUND",
                   "level": "error", "message": "x", "suggestion": "", "context": "", "resolution": None})
    run.write_json("issues.json", issues)

    assert steps.resolve(run_id, None, "accept", all_warnings=True)["state"] == "needs_review"  # 错误未处理
    assert steps.report(run_id)["error"]["code"] == "INVALID_STATE"
    assert steps.resolve(run_id, "i99", "edit", value="abc")["error"]["code"] == "INVALID_INPUT"

    env = steps.resolve(run_id, "i99", "edit", value="1,150 亿元", note="对照原文", by="agent")
    assert env["ok"] and env["state"] == "reviewed"
    rec = next(r for r in json.loads(run.path("records.json").read_text("utf-8")) if r["id"] == "d2.operating_revenue")
    assert rec["value"] == 1150 and rec["status"] == "edited"


def test_report(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    run_id = _uploaded_run(tmp_path)
    steps.propose_schema(run_id)
    steps.confirm_schema(run_id)
    steps.extract(run_id)
    steps.resolve(run_id, None, "accept", all_warnings=True)

    env = steps.report(run_id)
    assert env["ok"], env["error"]
    assert env["state"] == "reported"
    wb = openpyxl.load_workbook(env["data"]["report_path"])
    assert wb.sheetnames == ["概览", "数据明细", "分析", "校验与复核", "来源"]
    assert len(wb["分析"]._charts) >= 1 and len(wb["概览"]._charts) == 1
    assert "模拟数据" in str(wb["概览"]["B3"].value)
    detail = wb["数据明细"]
    assert detail["A2"].value == "营业收入" and detail["C2"].value == pytest.approx(1234.56)


def test_run_all(tmp_path):
    pytest.importorskip("openpyxl")
    a = make_pdf(tmp_path / "a.pdf", ["营业收入 100 亿元 净利润 20 亿元"])
    env = steps.run_all([], "测试", files=[str(a)])
    assert env["ok"], env["error"]
    assert env["state"] == "reported"
