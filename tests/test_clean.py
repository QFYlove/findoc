import pytest

from core.clean import clean_value, parse_number
from core.models import FieldSpec
from core.rules import RuleError, parse_rule


def money(unit="亿元"):
    return FieldSpec(key="rev", name="营业收入", type="money", unit=unit)


def pct():
    return FieldSpec(key="fee", name="费率", type="percent", unit="%")


@pytest.mark.parametrize("raw,unit,expected", [
    ("1,234.56 亿元", "", 1234.56),
    ("491,204", "百万元", 4912.04),
    ("(3,000)", "万元", -0.3),
    ("１２３４５６７８９００", "元", 123.456789),
])
def test_money(raw, unit, expected):
    r = clean_value(raw, unit, money())
    assert r.value == pytest.approx(expected)
    assert not r.flags


def test_money_without_unit_is_flagged():
    r = clean_value("1,000", "", money())
    assert r.value == 1000 and r.flags == ["UNIT_ASSUMED"]


@pytest.mark.parametrize("raw,unit,expected,flags", [
    ("0.30%/年", "", 0.30, []),
    ("1.5", "%", 1.5, []),
    ("0.015", "", 1.5, ["UNIT_ASSUMED"]),
])
def test_percent(raw, unit, expected, flags):
    r = clean_value(raw, unit, pct())
    assert r.value == pytest.approx(expected) and r.flags == flags


@pytest.mark.parametrize("raw", ["—", "不适用", "N/A", "", None])
def test_null_marks(raw):
    assert clean_value(raw, "", money()).value is None


def test_date_and_parse_failure():
    d = FieldSpec(key="d", name="日期", type="date")
    assert clean_value("2025年3月8日", "", d).value == "2025-03-08"
    assert clean_value("2025-12", "", d).value == "2025-12"
    assert clean_value("见附注", "", money()).error


def test_parse_number():
    assert parse_number("−12.5") == -12.5
    assert parse_number("(1,000.5)") == -1000.5


def test_rules():
    r = parse_rule("total_assets = total_liabilities + equity", {"total_assets", "total_liabilities", "equity"})
    assert r.check({"total_assets": 100, "total_liabilities": 60, "equity": 40}, 0.005)[0]
    assert not r.check({"total_assets": 100, "total_liabilities": 60, "equity": 30}, 0.005)[0]
    assert r.check({"total_assets": 100}, 0.005) is None  # 缺字段时跳过
    r2 = parse_rule("net_profit / revenue <= 1")
    assert r2.check({"net_profit": 5, "revenue": 0}, 0) is None  # 除零时跳过
    assert r2.check({"net_profit": 5, "revenue": 10}, 0)[0]


@pytest.mark.parametrize("expr", ["__import__('os')", "a = b; c", "a + b", "a == b", "x = y", "a = (b"])
def test_rules_reject(expr):
    with pytest.raises(RuleError):
        parse_rule(expr, {"a", "b"})
