"""AI 提取 + 规则清洗。先按字段关键词筛出相关页，再交给模型，控制 token 成本。"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor

from .clean import CleanResult, clean_value
from .llm import chat_json, fake_handler
from .models import Document, FieldSpec, ParsedDocument, Record, Schema

MAX_PAGES = 12
PAGES_PER_FIELD = 2
PAGE_CHARS = 3500
LLM_CONCURRENCY = 3


def _squash(s: str) -> str:
    return re.sub(r"\s+", "", s)


def select_pages(doc: ParsedDocument, fields: list[FieldSpec]) -> list[int]:
    """为每个字段挑出关键词命中最多（且数字较密集）的页，合并后不超过 MAX_PAGES 页。"""
    squashed = {p.page: _squash(p.text) for p in doc.pages}
    density = {p.page: sum(c.isdigit() for c in p.text) / max(len(p.text), 1) for p in doc.pages}
    cover: dict[int, int] = {}  # 页码 → 覆盖的字段数
    for f in fields:
        terms = [_squash(t) for t in [f.name, *f.aliases] if t.strip()]
        scored = []
        for page, text in squashed.items():
            hits = sum(text.count(t) for t in terms)
            if hits:
                scored.append((min(hits, 5) * (1 + 5 * density[page]), page))
        for _, page in sorted(scored, reverse=True)[:PAGES_PER_FIELD]:
            cover[page] = cover.get(page, 0) + 1
    picked = sorted(cover, key=lambda p: (-cover[p], p))[: MAX_PAGES - 1]
    first = doc.pages[0].page
    # 第 1 页通常有机构名和报告期
    return sorted(set(picked) | {first})


def extract_all(schema: Schema, documents: list[Document], parsed: dict[str, ParsedDocument],
                progress=None) -> tuple[list[Record], dict[str, dict]]:
    """并发提取所有文档。返回记录列表和每份文档的元信息 {doc_id: {entity, period, pages_used}}。"""
    def work(doc: Document):
        return doc.id, extract_one(schema, doc, parsed[doc.id])

    records: list[Record] = []
    meta: dict[str, dict] = {}
    done = 0
    with ThreadPoolExecutor(max_workers=LLM_CONCURRENCY) as pool:
        for doc_id, (recs, info) in pool.map(work, documents):
            records += recs
            meta[doc_id] = info
            done += 1
            if progress:
                progress(f"已提取 {done}/{len(documents)} 份文档")
    return records, meta


def extract_one(schema: Schema, doc: Document, parsed: ParsedDocument) -> tuple[list[Record], dict]:
    pages = select_pages(parsed, schema.fields)
    by_page = {p.page: p for p in parsed.pages}
    payload = {
        "fields": [f.model_dump(include={"key", "name", "type", "unit", "aliases", "description"})
                   for f in schema.fields],
        "document": {
            "title": doc.title,
            "pages": [{"page": n, "text": by_page[n].text[:PAGE_CHARS]} for n in pages],
        },
    }
    result = chat_json("extract", payload)
    values = {str(v.get("key")): v for v in result.get("values", []) if isinstance(v, dict)}

    records: list[Record] = []
    for f in schema.fields:
        v = values.get(f.key) or {}
        raw = v.get("value")
        raw = None if raw is None else str(raw)
        cleaned: CleanResult = clean_value(raw, str(v.get("unit") or ""), f)
        flags = list(cleaned.flags)
        if cleaned.error:
            flags.append("PARSE_FAILED:" + cleaned.error)
        page = v.get("page")
        page = page if isinstance(page, int) and page in by_page else None
        records.append(Record(
            id=f"{doc.id}.{f.key}",
            doc_id=doc.id,
            field=f.key,
            raw_value=raw,
            value=cleaned.value,
            unit=f.unit,
            source_unit=cleaned.source_unit,
            quote=str(v.get("quote") or "")[:300],
            page=page,
            confidence=_confidence(v.get("confidence")),
            flags=flags,
        ))
    info = {
        "entity": str(result.get("entity") or "")[:30],
        "period": str(result.get("period") or "")[:30],
        "pages_used": pages,
    }
    return records, info


def _confidence(value) -> float:
    try:
        return max(0.0, min(1.0, float(value)))
    except (TypeError, ValueError):
        return 0.0


@fake_handler("extract")
def _fake_extract(payload: dict) -> dict:
    """在给出的页面中找“字段名 + 数字”，模拟一次合理的提取。"""
    values = []
    pages = payload["document"]["pages"]
    for f in payload["fields"]:
        found = None
        for term in [f["name"], *f.get("aliases", [])]:
            for p in pages:
                for line in p["text"].splitlines():
                    m = re.search(re.escape(term) + r"[^\d\-(（]{0,10}([-(（]?[\d,]+(?:\.\d+)?[)）]?\s*(?:%|亿元|万元|元)?)", line)
                    if m:
                        found = {"key": f["key"], "value": m.group(1).strip(), "unit": "", "quote": line.strip()[:80],
                                 "page": p["page"], "confidence": 0.9}
                        break
                if found:
                    break
            if found:
                break
        values.append(found or {"key": f["key"], "value": None, "unit": "", "quote": "", "page": None, "confidence": 0})
    title = payload["document"]["title"]
    return {"entity": "【模拟】" + title[:10], "period": "", "values": values}
