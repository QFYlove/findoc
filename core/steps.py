"""流水线的每一步。CLI 和 API 调用这里的函数，返回统一的 JSON 信封：

{"ok", "run_id", "state", "data", "error", "warnings", "next_actions"}
"""

from __future__ import annotations

import functools
from pathlib import Path
from typing import Callable

from .config import get_settings
from .errors import FindocError
from .models import Candidate, Decision, Document, Issue, ParsedDocument, Record, Resolution, Schema
from .run import Run, now

Envelope = dict


def envelope(run: Run | None, data: dict | None = None, error: FindocError | None = None,
             warnings: list | None = None) -> Envelope:
    return {
        "ok": error is None,
        "run_id": run.meta.id if run else None,
        "state": run.meta.state if run else None,
        "data": data or {},
        "error": error.to_dict() if error else None,
        "warnings": warnings or [],
        "next_actions": run.next_actions() if run else [],
    }


def step(fn: Callable[..., Envelope]) -> Callable[..., Envelope]:
    """把 FindocError 转成信封；失败时在 run.json 中记录 last_error。"""

    @functools.wraps(fn)
    def wrapper(run_id: str, *args, **kwargs) -> Envelope:
        run = None
        try:
            run = Run.load(run_id)
            return fn(run, *args, **kwargs)
        except FindocError as e:
            if run is not None:
                run.meta.last_error = {**e.to_dict(), "step": fn.__name__, "at": now()}
                run.save()
            return envelope(run, error=e)

    return wrapper


# ---------- 创建 ----------

def new_run(goal: str = "") -> Envelope:
    run = Run.create(goal.strip())
    return envelope(run, {"goal": run.meta.goal})


# ---------- 发现 ----------

@step
def discover(run: Run, urls: list[str]) -> Envelope:
    from .discover import discover_urls
    from .discover.rank import rank

    run.require("created", "discovered")
    urls = [u for u in (u.strip() for u in urls) if u]
    if not urls:
        raise FindocError("INVALID_INPUT", "至少提供一个链接")

    candidates, errors = discover_urls(urls, run.meta.goal)
    if not candidates:
        first = errors[0] if errors else {"code": "NO_DOCUMENT_FOUND", "message": "没有找到文档"}
        raise FindocError(first["code"], first["message"], first.get("suggestion", ""))

    picked = rank(candidates, run.meta.goal, get_settings().max_documents)
    run.write_json("candidates.json", [c.model_dump() for c in candidates])
    run.advance("discovered")
    warnings = [f"{e['url']}：{e['message']}" for e in errors]
    if not picked:
        warnings.append("候选文档中没有与目标匹配的，请换一个更具体的链接，或从候选中手动选择")
    elif len(picked) < get_settings().max_documents:
        warnings.append(f"只有 {len(picked)} 份文档与目标匹配")
    return envelope(run, {
        "total": len(candidates),
        "recommended": picked,
        "candidates": [c.model_dump() for c in _order(candidates, picked)],
    }, warnings=warnings)


def _order(candidates: list[Candidate], picked: list[str]) -> list[Candidate]:
    """推荐项排在前面，其余保持发现顺序。"""
    rank_of = {cid: i for i, cid in enumerate(picked)}
    return sorted(candidates, key=lambda c: rank_of.get(c.id, len(picked)))


# ---------- 选择 ----------

@step
def select(run: Run, ids: list[str] | None = None, auto: bool = False, by: str = "human") -> Envelope:
    run.require("discovered", "documents_selected")
    candidates = [Candidate.model_validate(c) for c in run.read_json("candidates.json")]
    by_id = {c.id: c for c in candidates}
    limit = get_settings().max_documents

    if auto:
        ids = [c.id for c in candidates if c.recommended]
        by = "auto"
    ids = list(dict.fromkeys(ids or []))
    if not ids:
        raise FindocError("INVALID_INPUT", "请指定要处理的候选 id，或使用 --auto 采用推荐")
    if len(ids) > limit:
        raise FindocError("INVALID_INPUT", f"一次最多处理 {limit} 份文档，当前选择了 {len(ids)} 份")
    unknown = [i for i in ids if i not in by_id]
    if unknown:
        raise FindocError("INVALID_INPUT", f"候选中没有：{', '.join(unknown)}")

    run.meta.documents = [
        Document(id=f"d{n}", title=by_id[cid].title, origin="url", url=by_id[cid].url, type=by_id[cid].type)
        for n, cid in enumerate(ids, 1)
    ]
    run.meta.decisions.append(Decision(point="select", by=by, at=now(), detail={"candidates": ids}))  # type: ignore[arg-type]
    run.advance("documents_selected")
    return envelope(run, {"documents": [d.model_dump() for d in run.meta.documents]})


# ---------- 上传 ----------

@step
def upload(run: Run, files: list[str]) -> Envelope:
    from .fetch import copy_upload

    run.require("created", "discovered", "documents_selected")
    limit = get_settings().max_documents
    if not files:
        raise FindocError("INVALID_INPUT", "至少提供一个文件")
    if len(files) > limit:
        raise FindocError("INVALID_INPUT", f"一次最多处理 {limit} 份文档")

    docs_dir = run.path("documents")
    docs_dir.mkdir(exist_ok=True)
    documents = []
    for n, f in enumerate(files, 1):
        src = Path(f).expanduser()
        doc = Document(id=f"d{n}", title=src.name, origin="upload")
        copy_upload(src, doc, docs_dir)
        documents.append(doc)

    run.meta.documents = documents
    run.meta.decisions.append(Decision(point="select", by="human", at=now(), detail={"uploaded": [d.title for d in documents]}))
    run.advance("documents_selected")
    return envelope(run, {"documents": [d.model_dump() for d in documents]})


# ---------- 下载 + 解析 ----------

@step
def parse(run: Run) -> Envelope:
    from .fetch import download
    from .net import Http
    from .parse import parse_document

    run.require("documents_selected", "parsed")
    run.invalidate_after("schema_proposed.json")
    run.path("schema_proposed.json").unlink(missing_ok=True)
    docs_dir = run.path("documents")
    docs_dir.mkdir(exist_ok=True)
    warnings: list[str] = []

    with Http() as http:
        for n, doc in enumerate(run.meta.documents, 1):
            run.progress(f"正在下载并解析 {n}/{len(run.meta.documents)}：{doc.title}")
            try:
                if doc.path is None:
                    download(http, doc, docs_dir)
                parsed = parse_document(doc.id, run.path(doc.path), doc.type)  # type: ignore[arg-type]
                run.write_json(f"parsed/{doc.id}.json", parsed.model_dump())
                doc.pages = len(parsed.pages)
                doc.status = "parsed"
                doc.error = None
            except FindocError as e:
                doc.status = "failed"
                doc.error = e.to_dict()
                warnings.append(f"{doc.id}（{doc.title}）：{e.message}")
            run.save()  # 每份文档处理完立即保存，供前端查看进度

    ok = [d for d in run.meta.documents if d.status == "parsed"]
    if not ok:
        first = run.meta.documents[0].error or {}
        raise FindocError(first.get("code", "UNSUPPORTED_FORMAT"), "所有文档都无法解析", first.get("suggestion", ""))
    run.advance("parsed")
    run.meta.warnings = warnings
    run.save()
    return envelope(run, {"documents": [d.model_dump() for d in run.meta.documents]}, warnings=warnings)


# ---------- 字段方案 ----------

def _parsed_docs(run: Run) -> tuple[list[Document], dict[str, ParsedDocument]]:
    docs = [d for d in run.meta.documents if d.status == "parsed"]
    parsed = {d.id: ParsedDocument.model_validate(run.read_json(f"parsed/{d.id}.json")) for d in docs}
    return docs, parsed


AFTER_PARSE = ("parsed", "schema_proposed", "schema_confirmed", "needs_review", "reviewed", "reported")


@step
def propose_schema(run: Run) -> Envelope:
    from .schema import propose, sample

    run.require(*AFTER_PARSE)
    docs, parsed = _parsed_docs(run)
    run.progress("AI 正在阅读文档并提议字段")
    schema, warnings = propose(run.meta.goal, [sample(parsed[d.id], d.title) for d in docs])
    run.invalidate_after("schema_proposed.json")
    run.write_json("schema_proposed.json", schema.model_dump())
    run.meta.warnings = warnings
    run.advance("schema_proposed")
    return envelope(run, schema.model_dump(), warnings=warnings)


@step
def confirm_schema(run: Run, data: dict | None = None, by: str = "human") -> Envelope:
    """data 为空时采用提议版；否则校验并采用传入的方案。"""
    from .schema import validate_schema

    run.require(*AFTER_PARSE[1:])
    if data is None:
        data = run.read_json("schema_proposed.json")
    schema, warnings = validate_schema(data)
    run.invalidate_after("schema.json")
    run.write_json("schema.json", schema.model_dump())
    run.meta.decisions.append(Decision(point="schema", by=by, at=now(),  # type: ignore[arg-type]
                                       detail={"fields": [f.key for f in schema.fields]}))
    run.meta.warnings = warnings
    run.advance("schema_confirmed")
    return envelope(run, schema.model_dump(), warnings=warnings)


# ---------- 提取 + 清洗 + 校验 ----------

@step
def extract(run: Run) -> Envelope:
    from .extract import extract_all
    from .validate import validate

    run.require("schema_confirmed", "needs_review", "reviewed", "reported")
    schema = Schema.model_validate(run.read_json("schema.json"))
    docs, parsed = _parsed_docs(run)
    run.invalidate_after("schema.json")

    run.progress(f"AI 正在提取 {len(docs)} 份文档")
    records, meta = extract_all(schema, docs, parsed, progress=run.progress)
    for d in docs:
        d.entity = meta[d.id]["entity"]
        d.period = meta[d.id]["period"]

    run.progress("正在校验")
    issues = validate(schema, records, run.meta.documents, parsed)
    run.write_json("records.json", [r.model_dump() for r in records])
    run.write_json("issues.json", [i.model_dump() for i in issues])
    run.meta.warnings = []
    run.advance("needs_review" if issues else "reviewed")
    return envelope(run, _summary(records, issues))


def _summary(records: list[Record], issues: list[Issue]) -> dict:
    open_ = [i for i in issues if i.resolution is None]
    return {
        "records": len(records),
        "found": sum(1 for r in records if r.raw_value is not None),
        "counts": {
            "error": sum(1 for i in open_ if i.level == "error"),
            "warning": sum(1 for i in open_ if i.level == "warning"),
            "resolved": len(issues) - len(open_),
        },
    }


# ---------- 复核 ----------

def _load_review(run: Run) -> tuple[Schema, list[Record], list[Issue]]:
    schema = Schema.model_validate(run.read_json("schema.json"))
    records = [Record.model_validate(r) for r in run.read_json("records.json")]
    issues = [Issue.model_validate(i) for i in run.read_json("issues.json")]
    return schema, records, issues


@step
def list_issues(run: Run, level: str | None = None, include_resolved: bool = False) -> Envelope:
    run.require("needs_review", "reviewed", "reported")
    schema, records, issues = _load_review(run)
    fields = {f.key: f for f in schema.fields}
    recs = {r.id: r for r in records}
    docs = {d.id: d for d in run.meta.documents}
    out = []
    for i in issues:
        if level and i.level != level:
            continue
        if i.resolution and not include_resolved:
            continue
        item = i.model_dump()
        item["document"] = docs[i.doc_id].label
        r = recs.get(i.record_id or "")
        if r:
            f = fields[r.field]
            item["record"] = {"field": f.key, "name": f.name, "type": f.type, "value": r.value, "unit": r.unit,
                              "raw_value": r.raw_value, "source_unit": r.source_unit, "quote": r.quote,
                              "page": r.page, "confidence": r.confidence, "status": r.status}
        out.append(item)
    return envelope(run, {"issues": out, **_summary(records, issues)})


@step
def resolve(run: Run, issue_id: str | None, action: str, value: str | None = None, note: str = "",
            by: str = "human", all_warnings: bool = False) -> Envelope:
    """处理复核问题。all_warnings=True 时把所有未处理的警告一并 accept。"""
    from .clean import clean_value

    run.require("needs_review", "reviewed")
    if action not in ("accept", "edit", "discard"):
        raise FindocError("INVALID_INPUT", "action 只能是 accept / edit / discard")
    if by not in ("human", "agent", "auto"):
        raise FindocError("INVALID_INPUT", "by 只能是 human / agent")
    schema, records, issues = _load_review(run)
    fields = {f.key: f for f in schema.fields}
    recs = {r.id: r for r in records}
    stamp = {"by": by, "at": now()}

    if all_warnings:
        if action != "accept":
            raise FindocError("INVALID_INPUT", "批量处理只支持 accept")
        targets = [i for i in issues if i.level == "warning" and i.resolution is None]
        for i in targets:
            i.resolution = Resolution(action="accept", note=note or "批量确认", **stamp)
    else:
        issue = next((i for i in issues if i.id == issue_id), None)
        if issue is None:
            raise FindocError("INVALID_INPUT", f"没有问题 {issue_id}")
        rec = recs.get(issue.record_id or "")
        if action in ("edit", "discard") and rec is None:
            raise FindocError("INVALID_INPUT", "该问题不对应单条数据（如勾稽关系），只能 accept；如需改值，请处理相关字段的问题")
        new_value = None
        if action == "edit":
            if value is None or not str(value).strip():
                raise FindocError("INVALID_INPUT", "edit 需要提供 --value")
            f = fields[rec.field]  # type: ignore[union-attr]
            cleaned = clean_value(str(value), f.unit, f)
            if cleaned.error or cleaned.value is None:
                raise FindocError("INVALID_INPUT", cleaned.error or f"无法解析：{value}")
            new_value = cleaned.value
            rec.value = new_value  # type: ignore[union-attr]
            rec.status = "edited"  # type: ignore[union-attr]
        elif action == "discard":
            rec.value = None  # type: ignore[union-attr]
            rec.status = "discarded"  # type: ignore[union-attr]
        issue.resolution = Resolution(action=action, value=new_value, note=note, **stamp)  # type: ignore[arg-type]
        if rec is not None and action in ("edit", "discard"):
            # 改值或作废后，这条数据上的其他问题一并关闭
            for other in issues:
                if other.record_id == rec.id and other.resolution is None:
                    other.resolution = Resolution(action=action, value=new_value, note=f"随 {issue.id} 一并处理", **stamp)  # type: ignore[arg-type]

    for r in records:
        mine = [i for i in issues if i.record_id == r.id]
        if r.status == "flagged" and mine and all(i.resolution for i in mine):
            r.status = "accepted"
    run.write_json("records.json", [r.model_dump() for r in records])
    run.write_json("issues.json", [i.model_dump() for i in issues])

    open_errors = [i for i in issues if i.level == "error" and i.resolution is None]
    if not open_errors and run.meta.state == "needs_review":
        by_actor: dict[str, int] = {}
        for i in issues:
            if i.resolution:
                by_actor[i.resolution.by] = by_actor.get(i.resolution.by, 0) + 1
        run.meta.decisions.append(Decision(point="review", by=by, at=now(), detail={"resolved_by": by_actor}))  # type: ignore[arg-type]
        run.advance("reviewed")
    else:
        run.save()
    return envelope(run, _summary(records, issues))


# ---------- 报告 ----------

@step
def report(run: Run) -> Envelope:
    run.require("reviewed", "reported")
    from .analyze import analyze
    from .report import build_report

    schema, records, issues = _load_review(run)
    run.progress("正在分析数据")
    analysis = analyze(run.meta.goal, schema, records, run.meta.documents)
    run.write_json("analysis.json", analysis)
    run.progress("正在生成 Excel")
    path = build_report(run, schema, records, issues, analysis)
    run.advance("reported")
    return envelope(run, {
        "report_path": str(path),
        "highlights": analysis["highlights"],
        "charts": [c["title"] for c in analysis["charts"]],
        "resolved_by_agent": sum(1 for i in issues if i.resolution and i.resolution.by == "agent"),
        "unresolved_warnings": sum(1 for i in issues if i.resolution is None),
    })


# ---------- 状态 ----------

@step
def status(run: Run) -> Envelope:
    return envelope(run, {
        "goal": run.meta.goal,
        "documents": [{**d.model_dump(), "label": d.label} for d in run.meta.documents],
        "decisions": [d.model_dump() for d in run.meta.decisions],
        "last_error": run.meta.last_error,
        "job": run.meta.job,
    }, warnings=run.meta.warnings)


# ---------- 一键模式 ----------

def run_all(urls: list[str], goal: str = "", files: list[str] | None = None) -> Envelope:
    """全自动跑完。遇到错误级问题时停在 needs_review，由人或 agent 复核后再执行 report。"""
    env = new_run(goal)
    run_id = env["run_id"]
    chain = [
        (lambda: upload(run_id, files)) if files else (lambda: discover(run_id, urls)),
        *([] if files else [lambda: select(run_id, auto=True)]),
        lambda: parse(run_id),
        lambda: propose_schema(run_id),
        lambda: confirm_schema(run_id, by="auto"),
        lambda: extract(run_id),
    ]
    warnings: list[str] = []
    for fn in chain:
        env = fn()
        warnings += env.get("warnings", [])
        if not env["ok"]:
            return {**env, "warnings": warnings}
    if env["state"] == "needs_review":
        if env["data"]["counts"]["error"]:
            env = list_issues(run_id, level="error")
            return {**env, "warnings": warnings}
        resolve(run_id, None, "accept", note="一键模式自动确认警告", by="auto", all_warnings=True)
    env = report(run_id)
    return {**env, "warnings": warnings + env.get("warnings", [])}
