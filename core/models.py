from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

DocType = Literal["pdf", "docx", "md", "doc", "unknown"]
Actor = Literal["human", "agent", "auto"]


class Candidate(BaseModel):
    id: str
    url: str
    title: str
    type: DocType
    source_url: str
    layer: Literal["direct", "static", "follow", "render", "crawl"]
    context: str = ""
    recommended: bool = False
    reason: str = ""


class Document(BaseModel):
    id: str
    title: str
    origin: Literal["url", "upload"]
    url: str | None = None
    type: DocType = "unknown"
    path: str | None = None  # 相对运行目录
    size: int | None = None
    pages: int | None = None
    status: Literal["pending", "downloaded", "parsed", "failed"] = "pending"
    error: dict | None = None
    entity: str = ""  # 提取阶段识别出的机构名
    period: str = ""  # 提取阶段识别出的报告期

    @property
    def label(self) -> str:
        """报告中的列名，例如“中国银行 2025年年报”。"""
        text = " ".join(x for x in (self.entity, self.period) if x)
        return text or self.title


class Page(BaseModel):
    page: int
    text: str
    tables: list[list[list[str]]] = Field(default_factory=list)


class ParsedDocument(BaseModel):
    doc_id: str
    type: DocType
    pages: list[Page]


class Decision(BaseModel):
    point: Literal["select", "schema", "review"]
    by: Actor
    at: str
    detail: dict = Field(default_factory=dict)


class RunMeta(BaseModel):
    id: str
    state: str
    goal: str = ""
    created_at: str
    updated_at: str
    documents: list[Document] = Field(default_factory=list)
    decisions: list[Decision] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    last_error: dict | None = None
    job: dict | None = None  # Web 后台任务：{step, status, message, started_at, finished_at, result}


# ---------- 字段方案 ----------

FieldType = Literal["money", "number", "percent", "date", "text", "enum"]
MONEY_UNITS = ("元", "千元", "万元", "百万元", "千万元", "亿元")


class FieldSpec(BaseModel):
    key: str = Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")
    name: str = Field(min_length=1, max_length=40)
    type: FieldType
    unit: str = ""
    aliases: list[str] = Field(default_factory=list)
    description: str = ""
    required: bool = True
    min: float | None = None
    max: float | None = None
    options: list[str] = Field(default_factory=list)  # enum 的可选值


class RuleSpec(BaseModel):
    expr: str
    tolerance: float = 0.005
    description: str = ""


class Schema(BaseModel):
    doc_type: str
    consistent: bool = True  # 三份文档是否同一类型
    note: str = ""
    fields: list[FieldSpec] = Field(min_length=1, max_length=20)
    rules: list[RuleSpec] = Field(default_factory=list)


# ---------- 提取结果与校验 ----------

RecordStatus = Literal["ok", "flagged", "accepted", "edited", "discarded"]


class Record(BaseModel):
    id: str  # {doc_id}.{field}
    doc_id: str
    field: str
    raw_value: str | None
    value: float | str | None
    unit: str = ""
    source_unit: str = ""
    quote: str = ""
    page: int | None = None
    confidence: float = 0.0
    flags: list[str] = Field(default_factory=list)  # 清洗阶段的提示，如 UNIT_ASSUMED
    status: RecordStatus = "ok"


class Resolution(BaseModel):
    action: Literal["accept", "edit", "discard"]
    value: float | str | None = None
    by: Actor
    at: str
    note: str = ""


class Issue(BaseModel):
    id: str
    record_id: str | None  # 跨记录规则时为空
    doc_id: str
    code: str
    level: Literal["error", "warning"]
    message: str
    suggestion: str = ""
    context: str = ""  # 原文中引用附近的文字，供复核时对照
    resolution: Resolution | None = None
