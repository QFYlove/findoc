"""校验：核对原文引用、类型与范围、跨文档离群、勾稽关系。产出 issues，并标记有问题的记录。"""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from statistics import median

from .clean import normalize
from .models import Document, FieldSpec, Issue, ParsedDocument, Record, Schema
from .rules import parse_rule

QUOTE_MATCH = 0.85  # 引用与原文的最长公共片段占引用长度的比例
LOW_CONFIDENCE = 0.7
OUTLIER_RATIO = 1000
CONTEXT_CHARS = 160

SUGGESTIONS = {
    "QUOTE_MISSING": "查看原文确认数值后 edit，或 discard",
    "QUOTE_NOT_FOUND": "原文中找不到这段引用，数值可能是模型编造的；对照原文后 edit 或 discard",
    "VALUE_NOT_IN_QUOTE": "引用中不包含这个数字，对照原文后 edit 或 discard",
    "PARSE_FAILED": "按字段类型填写正确的值（edit），或 discard",
    "OUT_OF_RANGE": "核对单位和口径",
    "MISSING_REQUIRED": "确认文档中确实没有该数据后 accept，或在原文中找到后 edit",
    "LOW_CONFIDENCE": "核对字段口径是否符合说明",
    "UNIT_ASSUMED": "原文未标明单位，已按目标单位处理，核对是否正确",
    "CROSS_DOC_OUTLIER": "多半是单位错误（如万元与亿元），核对原文单位",
    "RULE_VIOLATION": "勾稽关系不成立，核对相关字段的口径和单位",
}


class _PageIndex:
    """去掉空白后的页面文字，以及到原文位置的映射，用于模糊查找引用和截取上下文。"""

    def __init__(self, text: str):
        self.text = text
        norm = normalize_keep(text)
        self.squashed_chars: list[str] = []
        self.positions: list[int] = []
        for i, c in enumerate(norm):
            if not c.isspace():
                self.squashed_chars.append(c)
                self.positions.append(i)
        self.norm = norm
        self.squashed = "".join(self.squashed_chars)

    def locate(self, quote_sq: str) -> tuple[float, str]:
        if not quote_sq or not self.squashed:
            return 0.0, ""
        idx = self.squashed.find(quote_sq)
        if idx >= 0:
            return 1.0, self._context(idx, idx + len(quote_sq))
        m = SequenceMatcher(None, quote_sq, self.squashed, autojunk=False).find_longest_match(
            0, len(quote_sq), 0, len(self.squashed))
        ratio = m.size / len(quote_sq)
        return ratio, self._context(m.b, m.b + m.size) if m.size else ""

    def _context(self, start: int, end: int) -> str:
        a = self.positions[start]
        b = self.positions[max(end - 1, start)] + 1
        lo, hi = max(0, a - CONTEXT_CHARS), min(len(self.norm), b + CONTEXT_CHARS)
        return ("…" if lo else "") + self.norm[lo:hi].strip() + ("…" if hi < len(self.norm) else "")


def normalize_keep(text: str) -> str:
    """全角转半角，但保留换行，便于复核时阅读。"""
    import unicodedata

    return unicodedata.normalize("NFKC", text)


def _squash(s: str) -> str:
    return re.sub(r"\s+", "", normalize(s))


def _digits(raw: str | None) -> str:
    """原始值中的数字部分，如 "(1,234.50)" → "1234.50"。"""
    if not raw:
        return ""
    m = re.search(r"\d[\d,]*(?:\.\d+)?", normalize(raw))
    return m.group(0).replace(",", "") if m else ""


def validate(schema: Schema, records: list[Record], documents: list[Document],
             parsed: dict[str, ParsedDocument]) -> list[Issue]:
    fields = {f.key: f for f in schema.fields}
    labels = {d.id: d.label for d in documents}
    issues: list[Issue] = []
    index_cache: dict[tuple[str, int], _PageIndex] = {}

    def page_index(doc_id: str, page: int) -> _PageIndex:
        key = (doc_id, page)
        if key not in index_cache:
            text = next((p.text for p in parsed[doc_id].pages if p.page == page), "")
            index_cache[key] = _PageIndex(text)
        return index_cache[key]

    def add(rec: Record | None, doc_id: str, code: str, level: str, message: str, context: str = "") -> None:
        issues.append(Issue(id=f"i{len(issues) + 1}", record_id=rec.id if rec else None, doc_id=doc_id,
                            code=code, level=level, message=message,  # type: ignore[arg-type]
                            suggestion=SUGGESTIONS.get(code, ""), context=context))

    for rec in records:
        if rec.doc_id not in parsed:
            continue
        f = fields[rec.field]
        where = f"{labels[rec.doc_id]} · {f.name}"

        for flag in rec.flags:
            if flag.startswith("PARSE_FAILED"):
                add(rec, rec.doc_id, "PARSE_FAILED", "error", f"{where}：{flag.split(':', 1)[1]}")
            elif flag == "UNIT_ASSUMED":
                add(rec, rec.doc_id, "UNIT_ASSUMED", "warning",
                    f"{where}：原文未标明单位，按{f.unit or '默认单位'}处理（原始值 {rec.raw_value}）")

        if rec.raw_value is None:
            if f.required:
                add(rec, rec.doc_id, "MISSING_REQUIRED", "warning", f"{where}：文档中没有找到")
            continue

        context = _check_quote(rec, f, where, parsed[rec.doc_id], page_index, add)
        _check_range(rec, f, where, add, context)
        if rec.confidence < LOW_CONFIDENCE:
            add(rec, rec.doc_id, "LOW_CONFIDENCE", "warning",
                f"{where}：模型置信度 {rec.confidence:.2f}，口径可能不符合“{f.description or f.name}”", context)

    _check_outliers(schema, records, labels, add)
    _check_rules(schema, records, labels, add)

    flagged = {i.record_id for i in issues if i.record_id}
    for rec in records:
        rec.status = "flagged" if rec.id in flagged else "ok"
    return issues


def _check_quote(rec: Record, f: FieldSpec, where: str, doc: ParsedDocument, page_index, add) -> str:
    q = _squash(rec.quote)
    if not q:
        add(rec, rec.doc_id, "QUOTE_MISSING", "error", f"{where}：模型没有给出原文引用（值为 {rec.raw_value}）")
        return ""
    pages = [rec.page] if rec.page else []
    pages += [p.page for p in doc.pages if p.page != rec.page]
    best_ratio, best_ctx, best_page = 0.0, "", None
    for n in pages:
        ratio, ctx = page_index(rec.doc_id, n).locate(q)
        if ratio > best_ratio:
            best_ratio, best_ctx, best_page = ratio, ctx, n
        if ratio >= 1.0:
            break
    if best_ratio < QUOTE_MATCH:
        add(rec, rec.doc_id, "QUOTE_NOT_FOUND", "error",
            f"{where}：原文中找不到引用“{rec.quote[:60]}”（最高匹配 {best_ratio:.0%}），值为 {rec.raw_value}", best_ctx)
        return best_ctx
    if best_page != rec.page:
        rec.page = best_page  # 引用实际在另一页，以原文为准修正页码

    if f.type in ("money", "number", "percent"):
        digits = _digits(rec.raw_value)
        if digits and digits not in q.replace(",", ""):
            add(rec, rec.doc_id, "VALUE_NOT_IN_QUOTE", "error",
                f"{where}：值 {rec.raw_value} 不在引用“{rec.quote[:60]}”中", best_ctx)
    return best_ctx


def _check_range(rec: Record, f: FieldSpec, where: str, add, context: str) -> None:
    if not isinstance(rec.value, (int, float)):
        return
    v = rec.value
    if f.min is not None and v < f.min or f.max is not None and v > f.max:
        add(rec, rec.doc_id, "OUT_OF_RANGE", "error",
            f"{where}：{_fmt(v)}{f.unit} 超出范围 [{_fmt(f.min)}, {_fmt(f.max)}]", context)
    elif f.type == "percent" and f.min is None and f.max is None and abs(v) > 100:
        add(rec, rec.doc_id, "OUT_OF_RANGE", "warning", f"{where}：{_fmt(v)}% 超过 100%，核对是否为百分比", context)


def _check_outliers(schema: Schema, records: list[Record], labels: dict, add) -> None:
    for f in schema.fields:
        if f.type not in ("money", "number"):
            continue
        recs = [r for r in records if r.field == f.key and isinstance(r.value, (int, float)) and r.value != 0]
        if len(recs) < 2:
            continue
        mid = median(abs(r.value) for r in recs)  # type: ignore[arg-type]
        for r in recs:
            ratio = abs(r.value) / mid  # type: ignore[arg-type]
            if len(recs) == 2:
                other = next(x for x in recs if x is not r)
                ratio = abs(r.value) / abs(other.value)  # type: ignore[arg-type]
            if ratio >= OUTLIER_RATIO or ratio <= 1 / OUTLIER_RATIO:
                times = ratio if ratio >= 1 else 1 / ratio
                direction = "大" if ratio >= 1 else "小"
                add(r, r.doc_id, "CROSS_DOC_OUTLIER", "warning",
                    f"{labels[r.doc_id]} · {f.name}：{_fmt(r.value)}{f.unit}，比其他文档{direction}约 {times:,.0f} 倍，"
                    f"可能是单位错误（原文单位：{r.source_unit or '未标明'}）")


def _check_rules(schema: Schema, records: list[Record], labels: dict, add) -> None:
    numeric = {f.key for f in schema.fields if f.type in ("money", "number", "percent")}
    names = {f.key: f.name for f in schema.fields}
    by_doc: dict[str, dict[str, float]] = {}
    for r in records:
        if isinstance(r.value, (int, float)) and r.status != "discarded":
            by_doc.setdefault(r.doc_id, {})[r.field] = float(r.value)
    for spec in schema.rules:
        rule = parse_rule(spec.expr, numeric)
        readable = spec.expr
        for k in sorted(rule.fields, key=len, reverse=True):
            readable = re.sub(rf"\b{k}\b", names[k], readable)
        for doc_id, values in by_doc.items():
            result = rule.check(values, spec.tolerance)
            if result and not result[0]:
                _, lhs, rhs = result
                add(None, doc_id, "RULE_VIOLATION", "warning",
                    f"{labels[doc_id]}：勾稽关系“{readable}”不成立（左边 {_fmt(lhs)}，右边 {_fmt(rhs)}）")


def _fmt(v) -> str:
    if v is None:
        return "—"
    if isinstance(v, float) and v.is_integer():
        return f"{int(v):,}"
    return f"{v:,.4g}" if isinstance(v, float) and abs(v) < 1 else f"{v:,.2f}" if isinstance(v, float) else str(v)
