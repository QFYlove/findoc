"""字段方案：AI 根据文档样本提议，人或 agent 确认后锁定。"""

from __future__ import annotations

import re

from pydantic import ValidationError

from .errors import FindocError
from .llm import chat_json, fake_handler
from .models import FieldSpec, ParsedDocument, RuleSpec, Schema
from .rules import RuleError, parse_rule

_HEADING = re.compile(r"^\s*(第[一二三四五六七八九十百\d]+[节章部分]|[一二三四五六七八九十]+、|\d+(\.\d+)+\s|[（(][一二三四五六七八九十]+[)）])")
SAMPLE_CHARS = 5000


def sample(doc: ParsedDocument, title: str) -> dict:
    """抽取文档样本：目录式标题、开头两页、数字最密集的两页。控制在约 5000 字以内。"""
    pages = doc.pages
    outline: list[str] = []
    for p in pages[:15]:
        for line in p.text.splitlines():
            line = line.strip()
            if _HEADING.match(line) and len(line) <= 40 and line not in outline:
                outline.append(line)
    head = "\n".join(p.text for p in pages[:2])[:1500]
    dense = sorted(pages[:40], key=_digit_density, reverse=True)[:2]
    table_heads = [" | ".join(t[0]) for p in pages[:40] for t in p.tables][:20]
    data = {
        "title": title,
        "pages": len(pages),
        "outline": outline[:60],
        "head": head,
        "data_pages": [{"page": p.page, "text": p.text[:1500]} for p in sorted(dense, key=lambda p: p.page)],
    }
    if table_heads:
        data["table_headers"] = table_heads
    return data


def _digit_density(page) -> float:
    text = page.text
    if len(text) < 200:
        return 0.0
    return sum(c.isdigit() for c in text) / len(text)


def propose(goal: str, samples: list[dict]) -> tuple[Schema, list[str]]:
    result = chat_json("schema", {"goal": goal, "documents": samples})
    return validate_schema(result)


def validate_schema(data: dict) -> tuple[Schema, list[str]]:
    """校验字段方案。无效的字段和规则会被丢弃并给出提示，而不是整体失败。"""
    warnings: list[str] = []
    if not isinstance(data, dict):
        raise FindocError("INVALID_INPUT", "字段方案必须是 JSON 对象")

    fields: list[FieldSpec] = []
    seen: set[str] = set()
    for raw in data.get("fields") or []:
        if isinstance(raw, dict):
            raw = {k: v for k, v in raw.items() if v is not None}
            raw["unit"] = _normalize_unit(raw.get("type"), raw.get("unit", ""))
        try:
            f = FieldSpec.model_validate(raw)
        except ValidationError as e:
            warnings.append(f"已忽略格式不正确的字段：{_short(raw)}（{e.errors()[0]['msg']}）")
            continue
        if f.key in seen:
            warnings.append(f"已忽略重复的字段：{f.key}")
            continue
        seen.add(f.key)
        fields.append(f)
    if not fields:
        raise FindocError("INVALID_INPUT", "字段方案中没有有效字段")

    rules: list[RuleSpec] = []
    numeric = {f.key for f in fields if f.type in ("money", "number", "percent")}
    for raw in data.get("rules") or []:
        try:
            r = RuleSpec.model_validate(raw)
            parse_rule(r.expr, numeric)
            rules.append(r)
        except (ValidationError, RuleError) as e:
            warnings.append(f"已忽略无效的勾稽规则：{_short(raw)}（{e}）")

    schema = Schema(
        doc_type=str(data.get("doc_type") or "未知类型"),
        consistent=bool(data.get("consistent", True)),
        note=str(data.get("note") or ""),
        fields=fields[:20],
        rules=rules,
    )
    if not schema.consistent:
        warnings.insert(0, f"文档类型不一致：{schema.note or '请确认是否继续'}")
    return schema, warnings


def _normalize_unit(ftype, unit) -> str:
    unit = str(unit or "").strip().replace("人民币", "")
    if ftype == "money":
        from .models import MONEY_UNITS

        return unit if unit in MONEY_UNITS else ("亿元" if "亿" in unit else "万元" if "万" in unit else "元")
    if ftype == "percent":
        return "%"
    return unit


def _short(raw) -> str:
    text = str(raw.get("key") or raw.get("expr") or raw) if isinstance(raw, dict) else str(raw)
    return text[:60]


@fake_handler("schema")
def _fake_schema(payload: dict) -> dict:
    return {
        "doc_type": "【模拟数据】金融机构文档",
        "consistent": True,
        "note": "",
        "fields": [
            {"key": "operating_revenue", "name": "营业收入", "type": "money", "unit": "亿元",
             "aliases": ["营业总收入"], "description": "合并口径", "required": True},
            {"key": "net_profit", "name": "净利润", "type": "money", "unit": "亿元", "aliases": [],
             "description": "合并口径", "required": True},
            {"key": "management_fee", "name": "管理费率", "type": "percent", "unit": "%",
             "aliases": ["固定管理费"], "description": "年化", "required": False, "min": 0, "max": 10},
        ],
        "rules": [{"expr": "net_profit <= operating_revenue", "tolerance": 0, "description": "净利润不超过营业收入"}],
    }
