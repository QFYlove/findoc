"""分析：整理对比表与排名，并让 AI 建议图表、写结论。

AI 只给出图表规格和文字，数据始终来自已复核的记录。结论中的每个数字都会与数据核对，对不上的结论会被丢弃。
"""

from __future__ import annotations

import re

from .config import get_settings
from .errors import FindocError
from .llm import chat_json, fake_handler
from .models import Document, Record, Schema

NUMERIC = ("money", "number", "percent")
MAX_CHARTS = 4


def analyze(goal: str, schema: Schema, records: list[Record], documents: list[Document]) -> dict:
    docs = _chronological(schema, records, [d for d in documents if any(r.doc_id == d.id for r in records)])
    values: dict[str, dict[str, float | str | None]] = {f.key: {} for f in schema.fields}
    statuses: dict[str, dict[str, str]] = {f.key: {} for f in schema.fields}
    for r in records:
        values[r.field][r.doc_id] = r.value
        statuses[r.field][r.doc_id] = r.status

    table = [{
        "field": f.key, "name": f.name, "type": f.type, "unit": f.unit,
        "values": {d.id: values[f.key].get(d.id) for d in docs},
        "status": {d.id: statuses[f.key].get(d.id, "") for d in docs},
    } for f in schema.fields]

    rankings = []
    for row in table:
        nums = {k: v for k, v in row["values"].items() if isinstance(v, (int, float))}
        if row["type"] in NUMERIC and len(nums) >= 2:
            rankings.append({"field": row["field"], "name": row["name"], "unit": row["unit"],
                             "order": sorted(nums, key=lambda k: nums[k], reverse=True)})

    numeric_rows = [r for r in table if r["type"] in NUMERIC and _count(r) > 0]
    charts: list[dict] = []
    highlights: list[str] = []
    source = "rule"
    warnings: list[str] = []
    if numeric_rows:
        try:
            result = chat_json("analyze", {
                "goal": goal,
                "doc_type": schema.doc_type,
                "documents": [{"id": d.id, "label": d.label} for d in docs],
                "fields": [{"key": r["field"], "name": r["name"], "type": r["type"], "unit": r["unit"],
                            "values": {k: _round(v) for k, v in r["values"].items()}} for r in numeric_rows],
            })
            charts = _valid_charts(result.get("charts"), numeric_rows, docs)
            highlights = _valid_highlights(result.get("highlights"), numeric_rows, docs)
            if highlights:
                source = "ai"
        except FindocError as e:
            warnings.append(f"AI 分析失败，已改用规则生成：{e.message}")
    if not charts:
        charts = _default_charts(numeric_rows, docs)
    if not highlights:
        highlights = _rule_highlights(rankings, docs)

    return {
        "doc_type": schema.doc_type,
        "columns": [{"doc_id": d.id, "label": d.label, "short": short, "title": d.title, "url": d.url}
                    for d, short in zip(docs, _short_labels(docs))],
        "table": table,
        "rankings": rankings,
        "charts": charts,
        "highlights": highlights,
        "highlights_source": source,
        "simulated": get_settings().llm_mode == "fake",
        "warnings": warnings,
    }


def _count(row: dict) -> int:
    return sum(isinstance(v, (int, float)) for v in row["values"].values())


def _chronological(schema: Schema, records: list[Record], docs: list[Document]) -> list[Document]:
    """有日期字段且每份文档都有值时，按日期从早到晚排列，折线图的走向才是时间顺序。"""
    for f in schema.fields:
        if f.type != "date":
            continue
        dates = {r.doc_id: r.value for r in records if r.field == f.key and isinstance(r.value, str)}
        if all(d.id in dates for d in docs):
            return sorted(docs, key=lambda d: dates[d.id])
    return docs


def _short_labels(docs: list[Document]) -> list[str]:
    """图表横轴用的短标签：同一机构只显示报告期，同一报告期只显示机构。"""
    entities = {d.entity for d in docs}
    periods = {d.period for d in docs}
    if len(entities) == 1 and all(d.period for d in docs) and len(periods) == len(docs):
        return [d.period for d in docs]
    if len(periods) == 1 and all(d.entity for d in docs) and len(entities) == len(docs):
        return [d.entity for d in docs]
    return [d.label for d in docs]


def _round(v):
    return round(v, 2) if isinstance(v, float) else v


def _valid_charts(raw, rows: list[dict], docs: list[Document]) -> list[dict]:
    by_key = {r["field"]: r for r in rows}
    doc_ids = {d.id for d in docs}
    charts: list[dict] = []
    for c in raw if isinstance(raw, list) else []:
        if not isinstance(c, dict) or c.get("type") not in ("bar", "line", "pie"):
            continue
        keys = [k for k in dict.fromkeys(c.get("fields") or []) if k in by_key]
        if not keys or len({by_key[k]["unit"] for k in keys}) != 1:
            continue
        chart = {"type": c["type"], "title": str(c.get("title") or by_key[keys[0]]["name"])[:30],
                 "fields": keys[:6], "unit": by_key[keys[0]]["unit"], "doc_id": None}
        if c["type"] == "pie":
            doc_id = c.get("doc_id") if c.get("doc_id") in doc_ids else None
            doc_id = doc_id or next((d.id for d in docs if all(
                isinstance(by_key[k]["values"].get(d.id), (int, float)) for k in keys)), None)
            vals = [by_key[k]["values"].get(doc_id) for k in keys] if doc_id else []
            if len(keys) < 2 or not vals or any(not isinstance(v, (int, float)) or v < 0 for v in vals):
                continue
            chart["doc_id"] = doc_id
        elif sum(_count(by_key[k]) for k in keys) < 2:
            continue
        charts.append(chart)
        if len(charts) >= MAX_CHARTS:
            break
    return charts


def _default_charts(rows: list[dict], docs: list[Document]) -> list[dict]:
    """按单位分组，每组一张柱状图。"""
    groups: dict[str, list[dict]] = {}
    for r in rows:
        if _count(r) >= 1:
            groups.setdefault(r["unit"], []).append(r)
    charts = []
    for unit, rs in groups.items():
        rs = rs[:4]
        title = "、".join(r["name"] for r in rs[:2]) + ("等" if len(rs) > 2 else "") + "对比"
        charts.append({"type": "bar", "title": title[:30], "fields": [r["field"] for r in rs], "unit": unit,
                       "doc_id": None})
    return charts[:MAX_CHARTS]


_NUM_IN_TEXT = re.compile(r"\d[\d,]*(?:\.\d+)?")


def _valid_highlights(raw, rows: list[dict], docs: list[Document]) -> list[str]:
    """丢弃包含数据中不存在的数字的结论，防止 AI 编造或自行计算。"""
    allowed: list[float] = []
    for r in rows:
        allowed += [float(v) for v in r["values"].values() if isinstance(v, (int, float))]
    label_numbers = {m.replace(",", "") for d in docs for m in _NUM_IN_TEXT.findall(d.label + d.title)}
    label_numbers |= {m.replace(",", "") for r in rows for m in _NUM_IN_TEXT.findall(r["name"])}

    def known(token: str) -> bool:
        t = token.replace(",", "")
        if t in label_numbers:
            return True
        x = float(t)
        return any(abs(abs(a) - x) <= max(abs(a) * 0.005, 0.006) for a in allowed)

    out = []
    for h in raw if isinstance(raw, list) else []:
        h = str(h).strip()
        if h and len(h) <= 120 and all(known(t) for t in _NUM_IN_TEXT.findall(h)):
            out.append(h)
    return out[:5]


def _rule_highlights(rankings: list[dict], docs: list[Document]) -> list[str]:
    labels = {d.id: d.label for d in docs}
    out = []
    for rk in rankings[:5]:
        top, bottom = rk["order"][0], rk["order"][-1]
        out.append(f"{rk['name']}：{labels[top]} 最高，{labels[bottom]} 最低")
    return out


@fake_handler("analyze")
def _fake_analyze(payload: dict) -> dict:
    fields = payload["fields"]
    return {
        "charts": [{"type": "bar", "title": f"【模拟】{fields[0]['name']}对比", "fields": [fields[0]["key"]]}],
        "highlights": [f"【模拟】共对比 {len(payload['documents'])} 份文档"],
    }
