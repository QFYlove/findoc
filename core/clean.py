"""规则清洗：把模型返回的原始字符串转换为 schema 规定的类型和单位。纯代码，不调用 AI。"""

from __future__ import annotations

import re
import unicodedata

from .models import MONEY_UNITS, FieldSpec

NULL_MARKS = {"", "-", "—", "--", "——", "/", "不适用", "无", "n/a", "na", "null", "none", "未披露"}

# 金额单位 → 相对“元”的倍数，长的在前，避免“万元”先匹配到“元”
MONEY_FACTORS = [
    ("万亿元", 1e12), ("千万元", 1e7), ("百万元", 1e6), ("亿元", 1e8), ("万元", 1e4), ("千元", 1e3), ("元", 1.0),
    ("万亿", 1e12), ("千万", 1e7), ("百万", 1e6), ("亿", 1e8), ("万", 1e4), ("千", 1e3),
    ("billion", 1e9), ("million", 1e6), ("thousand", 1e3),
]
_NUMBER = re.compile(r"[-+]?\d+(?:\.\d+)?")


class CleanResult:
    def __init__(self, value: float | str | None, source_unit: str = "", flags: list[str] | None = None,
                 error: str | None = None):
        self.value = value
        self.source_unit = source_unit
        self.flags = flags or []
        self.error = error  # 无法解析时的说明


def normalize(s: str) -> str:
    """全角转半角、统一空白。"""
    s = unicodedata.normalize("NFKC", s)
    return re.sub(r"\s+", " ", s).strip()


def clean_value(raw: str | None, unit_hint: str, field: FieldSpec) -> CleanResult:
    if raw is None:
        return CleanResult(None)
    text = normalize(str(raw))
    if text.lower() in NULL_MARKS:
        return CleanResult(None)
    unit_hint = normalize(unit_hint or "")
    if field.type == "money":
        return _money(text, unit_hint, field.unit or "元")
    if field.type == "number":
        return _number(text, unit_hint)
    if field.type == "percent":
        return _percent(text, unit_hint)
    if field.type == "date":
        return _date(text)
    if field.type == "enum":
        return _enum(text, field.options)
    return CleanResult(text)


def parse_number(text: str) -> float | None:
    """解析数值：去千分位，括号表示负数。"""
    t = normalize(text).replace(",", "").replace(" ", "")
    negative = bool(re.match(r"^\(.*\)$", t)) or t.startswith(("-", "−"))
    t = t.strip("()").replace("−", "-")
    m = _NUMBER.search(t)
    if not m:
        return None
    v = float(m.group(0))
    if negative and v > 0:
        v = -v
    return v


def money_factor(unit: str) -> float | None:
    u = normalize(unit).lower().replace("人民币", "").replace("rmb", "").replace("cny", "")
    for name, factor in MONEY_FACTORS:
        if name in u:
            return factor
    return None


def _money(text: str, unit_hint: str, target: str) -> CleanResult:
    v = parse_number(text)
    if v is None:
        return CleanResult(None, error=f"无法解析为金额：{text}")
    flags = []
    # 值本身带单位（“1,234.56 亿元”）优先，其次是模型给出的单位（通常来自表头“单位：百万元”）
    source = _unit_in(text) or unit_hint
    factor = money_factor(source) if source else None
    if factor is None:
        factor = money_factor(target) or 1.0
        source = target
        flags.append("UNIT_ASSUMED")
    target_factor = money_factor(target) or 1.0
    return CleanResult(round(v * factor / target_factor, 6), source, flags)


def _number(text: str, unit_hint: str) -> CleanResult:
    v = parse_number(text)
    if v is None:
        return CleanResult(None, error=f"无法解析为数值：{text}")
    return CleanResult(v, unit_hint)


def _percent(text: str, unit_hint: str) -> CleanResult:
    v = parse_number(text)
    if v is None:
        return CleanResult(None, error=f"无法解析为百分比：{text}")
    if "%" in text or "%" in unit_hint or "百分" in unit_hint:
        return CleanResult(v, "%")
    if "‰" in text:
        return CleanResult(v / 10, "‰")
    if abs(v) <= 1:
        # 没有百分号的小数，按比例换算，提示人工确认
        return CleanResult(round(v * 100, 6), "比例", ["UNIT_ASSUMED"])
    return CleanResult(v, "", ["UNIT_ASSUMED"])


_DATE_PATTERNS = [
    re.compile(r"(\d{4})\s*[年\-/.]\s*(\d{1,2})\s*[月\-/.]\s*(\d{1,2})\s*日?"),
    re.compile(r"(\d{4})\s*[年\-/.]\s*(\d{1,2})\s*月?"),
    re.compile(r"(\d{4})\s*年?"),
]


def _date(text: str) -> CleanResult:
    for pattern in _DATE_PATTERNS:
        m = pattern.search(text)
        if m:
            parts = [m.group(1)] + [g.zfill(2) for g in m.groups()[1:]]
            return CleanResult("-".join(parts))
    return CleanResult(None, error=f"无法解析为日期：{text}")


def _enum(text: str, options: list[str]) -> CleanResult:
    if not options:
        return CleanResult(text)
    for o in options:
        if normalize(o) == text:
            return CleanResult(o)
    for o in options:
        if normalize(o) in text or text in normalize(o):
            return CleanResult(o)
    return CleanResult(text, error=f"不在可选值中：{text}")


def _unit_in(text: str) -> str:
    for name, _ in MONEY_FACTORS:
        if name in text.lower():
            return name
    return ""


def is_money_unit(unit: str) -> bool:
    return unit in MONEY_UNITS
