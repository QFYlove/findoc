"""生成 Excel 报告。图表为 Excel 原生图表（openpyxl），打开后可直接编辑。"""

from __future__ import annotations

from pathlib import Path

from openpyxl import Workbook
from openpyxl.chart import BarChart, LineChart, PieChart, Reference
from openpyxl.chart.label import DataLabelList
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from .models import Issue, Record, Schema
from .run import Run, now

FONT = "等线"
INK = "1A1A1A"
ACCENT = "1F4D3A"
RED = "B33A2B"
MUTED = "6B6B6B"
SERIES_COLORS = ["1F4D3A", "C2A878", "7A8B99", "B33A2B", "4F6D5A", "8C6D46"]

H1 = Font(name=FONT, size=16, bold=True, color=INK)
H2 = Font(name=FONT, size=12, bold=True, color=ACCENT)
BODY = Font(name=FONT, size=10, color=INK)
SMALL = Font(name=FONT, size=9, color=MUTED)
HEAD = Font(name=FONT, size=10, bold=True, color="FFFFFF")
HEAD_FILL = PatternFill("solid", fgColor=ACCENT)
LINE = Border(bottom=Side(style="thin", color="D9D6CE"))
FILLS = {
    "edited": PatternFill("solid", fgColor="FFF4D6"),
    "discarded": PatternFill("solid", fgColor="EEEEEE"),
    "flagged": PatternFill("solid", fgColor="F8E1DD"),
}
STATUS_TEXT = {"ok": "通过", "flagged": "待复核", "accepted": "已确认", "edited": "已修改", "discarded": "已作废"}
ACTION_TEXT = {"accept": "确认原值", "edit": "修改", "discard": "作废"}
ACTOR_TEXT = {"human": "人工", "agent": "Agent", "auto": "自动"}
NUM_FORMAT = "#,##0.00"


def build_report(run: Run, schema: Schema, records: list[Record], issues: list[Issue], analysis: dict) -> Path:
    wb = Workbook()
    overview = wb.active
    overview.title = "概览"
    detail = wb.create_sheet("数据明细")
    charts_ws = wb.create_sheet("分析")
    review = wb.create_sheet("校验与复核")
    sources = wb.create_sheet("来源")

    columns = analysis["columns"]
    labels = {c["doc_id"]: c["label"] for c in columns}
    fields = {f.key: f for f in schema.fields}

    built = _analysis_sheet(charts_ws, analysis, labels)
    _overview_sheet(overview, run, schema, analysis, issues, built[:1])
    _detail_sheet(detail, analysis, columns)
    _review_sheet(review, issues, labels, records, fields)
    _sources_sheet(sources, records, fields, labels, {c["doc_id"]: c.get("url") for c in columns})

    for ws in wb.worksheets:
        ws.sheet_view.showGridLines = False

    path = run.path("report.xlsx")
    tmp = path.with_suffix(".tmp.xlsx")
    wb.save(tmp)
    tmp.replace(path)
    return path


# ---------- 各 sheet ----------

def _overview_sheet(ws: Worksheet, run: Run, schema: Schema, analysis: dict, issues: list[Issue],
                    charts: list) -> None:
    ws.column_dimensions["A"].width = 2
    ws.column_dimensions["B"].width = 16
    ws.column_dimensions["C"].width = 60
    ws["B2"] = "金融文档数据报告"
    ws["B2"].font = H1
    row = 3
    if analysis.get("simulated"):
        ws.cell(row, 2, "模拟数据：本报告在 fake 模式下生成，数值没有业务意义").font = Font(name=FONT, size=10, bold=True, color=RED)
        row += 1
    meta = [
        ("文档类型", schema.doc_type),
        ("目标", run.meta.goal or "（未填写）"),
        ("生成时间", now()),
        ("运行 ID", run.meta.id),
    ]
    row += 1
    for k, v in meta:
        ws.cell(row, 2, k).font = SMALL
        ws.cell(row, 3, v).font = BODY
        row += 1

    row += 1
    ws.cell(row, 2, "文档").font = H2
    row += 1
    for c in analysis["columns"]:
        ws.cell(row, 2, c["label"]).font = BODY
        cell = ws.cell(row, 3, c["title"])
        cell.font = BODY
        if c.get("url"):
            cell.hyperlink = c["url"]
        row += 1

    row += 1
    source = "AI 生成，已核对数字" if analysis.get("highlights_source") == "ai" else "按规则生成"
    ws.cell(row, 2, "关键结论").font = H2
    ws.cell(row, 3, source).font = SMALL
    row += 1
    for h in analysis["highlights"]:
        cell = ws.cell(row, 3, h)
        cell.font = BODY
        cell.alignment = Alignment(wrap_text=True, vertical="top")
        ws.cell(row, 2, "·").font = BODY
        row += 1

    row += 1
    ws.cell(row, 2, "复核").font = H2
    row += 1
    by = {"human": 0, "agent": 0, "auto": 0}
    for i in issues:
        if i.resolution:
            by[i.resolution.by] += 1
    open_ = sum(1 for i in issues if i.resolution is None)
    summary = (f"共 {len(issues)} 个问题：人工处理 {by['human']}，Agent 处理 {by['agent']}，"
               f"自动确认 {by['auto']}，未处理 {open_}")
    ws.cell(row, 3, summary).font = BODY
    row += 2

    for chart in charts:
        ws.add_chart(chart, f"B{row}")


def _detail_sheet(ws: Worksheet, analysis: dict, columns: list[dict]) -> None:
    headers = ["字段", "单位"] + [c["label"] for c in columns]
    _header(ws, 1, headers)
    for r, row in enumerate(analysis["table"], 2):
        ws.cell(r, 1, row["name"]).font = BODY
        ws.cell(r, 2, row["unit"]).font = SMALL
        for j, c in enumerate(columns, 3):
            v = row["values"].get(c["doc_id"])
            status = row["status"].get(c["doc_id"], "")
            cell = ws.cell(r, j, "已作废" if status == "discarded" else v)
            cell.font = BODY
            if isinstance(v, (int, float)):
                cell.number_format = NUM_FORMAT
            if status in FILLS:
                cell.fill = FILLS[status]
        for j in range(1, len(headers) + 1):
            ws.cell(r, j).border = LINE
    note_row = len(analysis["table"]) + 3
    ws.cell(note_row, 1, "黄色：复核时修改过；灰色：已作废；红色：有未处理的问题").font = SMALL
    _widths(ws, [22, 10] + [22] * len(columns))
    ws.freeze_panes = "C2"


def _analysis_sheet(ws: Worksheet, analysis: dict, labels: dict) -> list:
    """每张图在左侧放一张数据表，右侧放图。返回给概览页复用的图表副本。"""
    table = {r["field"]: r for r in analysis["table"]}
    columns = [c["doc_id"] for c in analysis["columns"]]
    shorts = {c["doc_id"]: c.get("short") or c["label"] for c in analysis["columns"]}
    row = 1
    copies = []
    for n, spec in enumerate(analysis["charts"]):
        ws.cell(row, 1, spec["title"]).font = H2
        row += 1
        top = row
        if spec["type"] == "pie":
            _header(ws, row, ["项目", f"{labels[spec['doc_id']]}（{spec['unit']}）"])
            for k in spec["fields"]:
                row += 1
                ws.cell(row, 1, table[k]["name"]).font = BODY
                c = ws.cell(row, 2, table[k]["values"].get(spec["doc_id"]))
                c.font, c.number_format = BODY, NUM_FORMAT
            chart_main, chart_copy = (_pie(ws, spec, top, row) for _ in range(2))
        else:
            _header(ws, row, ["文档"] + [f"{table[k]['name']}（{spec['unit']}）" for k in spec["fields"]])
            for doc_id in columns:
                row += 1
                ws.cell(row, 1, shorts[doc_id]).font = BODY
                for j, k in enumerate(spec["fields"], 2):
                    v = table[k]["values"].get(doc_id)
                    c = ws.cell(row, j, v if isinstance(v, (int, float)) else None)
                    c.font, c.number_format = BODY, NUM_FORMAT
            chart_main, chart_copy = (_bar_or_line(ws, spec, top, row) for _ in range(2))
        ws.add_chart(chart_main, f"{get_column_letter(len(spec['fields']) + 3)}{top}")
        if n == 0:
            copies.append(chart_copy)
        row = max(row + 2, top + 18)  # 给图表留出高度

    if analysis["rankings"]:
        ws.cell(row, 1, "排名").font = H2
        row += 1
        _header(ws, row, ["字段", "单位"] + [f"第 {i} 名" for i in range(1, len(columns) + 1)])
        for rk in analysis["rankings"]:
            row += 1
            ws.cell(row, 1, rk["name"]).font = BODY
            ws.cell(row, 2, rk["unit"]).font = SMALL
            for j, doc_id in enumerate(rk["order"], 3):
                ws.cell(row, j, labels[doc_id]).font = BODY
    _widths(ws, [24, 18, 18, 18, 18])
    return copies


def _bar_or_line(ws: Worksheet, spec: dict, top: int, bottom: int):
    chart = BarChart() if spec["type"] == "bar" else LineChart()
    if spec["type"] == "bar":
        chart.type = "col"
        chart.gapWidth = 80
    chart.title = spec["title"]
    chart.y_axis.title = spec["unit"]
    chart.y_axis.majorGridlines = None
    chart.height, chart.width = 8, 16
    data = Reference(ws, min_col=2, max_col=1 + len(spec["fields"]), min_row=top, max_row=bottom)
    cats = Reference(ws, min_col=1, min_row=top + 1, max_row=bottom)
    chart.add_data(data, titles_from_data=True)
    chart.set_categories(cats)
    for i, s in enumerate(chart.series):
        color = SERIES_COLORS[i % len(SERIES_COLORS)]
        if spec["type"] == "bar":
            s.graphicalProperties.solidFill = color
            s.graphicalProperties.line.solidFill = color
        else:
            s.graphicalProperties.line.solidFill = color
            s.graphicalProperties.line.width = 28000
            s.smooth = False
    chart.legend.position = "b"
    return chart


def _pie(ws: Worksheet, spec: dict, top: int, bottom: int):
    chart = PieChart()
    chart.title = spec["title"]
    chart.height, chart.width = 8, 12
    data = Reference(ws, min_col=2, min_row=top, max_row=bottom)
    cats = Reference(ws, min_col=1, min_row=top + 1, max_row=bottom)
    chart.add_data(data, titles_from_data=True)
    chart.set_categories(cats)
    chart.dataLabels = DataLabelList()
    chart.dataLabels.showPercent = True
    chart.legend.position = "r"
    return chart


def _review_sheet(ws: Worksheet, issues: list[Issue], labels: dict, records: list[Record], fields: dict) -> None:
    headers = ["编号", "文档", "字段", "级别", "代码", "说明", "处理", "修改后的值", "处理人", "时间", "备注"]
    _header(ws, 1, headers)
    recs = {r.id: r for r in records}
    for r, i in enumerate(issues, 2):
        rec = recs.get(i.record_id or "")
        res = i.resolution
        row = [
            i.id, labels.get(i.doc_id, i.doc_id), fields[rec.field].name if rec else "—",
            "错误" if i.level == "error" else "警告", i.code, i.message,
            ACTION_TEXT[res.action] if res else "未处理", res.value if res else None,
            ACTOR_TEXT.get(res.by, res.by) if res else "", res.at if res else "", res.note if res else "",
        ]
        for j, v in enumerate(row, 1):
            c = ws.cell(r, j, v)
            c.font = BODY
            c.border = LINE
            c.alignment = Alignment(wrap_text=j in (6, 11), vertical="top")
        if i.level == "error":
            ws.cell(r, 4).font = Font(name=FONT, size=10, color=RED, bold=True)
        if res is None:
            ws.cell(r, 7).fill = FILLS["flagged"]
    if not issues:
        ws.cell(2, 1, "没有发现问题").font = BODY
    _widths(ws, [6, 20, 14, 6, 20, 50, 10, 12, 8, 20, 30])
    ws.freeze_panes = "A2"


def _sources_sheet(ws: Worksheet, records: list[Record], fields: dict, labels: dict, urls: dict) -> None:
    headers = ["文档", "字段", "最终值", "单位", "原始值", "原文单位", "页码", "原文引用", "置信度", "状态", "来源链接"]
    _header(ws, 1, headers)
    for r, rec in enumerate(records, 2):
        f = fields[rec.field]
        row = [labels.get(rec.doc_id, rec.doc_id), f.name, rec.value, rec.unit, rec.raw_value, rec.source_unit,
               rec.page, rec.quote, rec.confidence, STATUS_TEXT.get(rec.status, rec.status), urls.get(rec.doc_id)]
        for j, v in enumerate(row, 1):
            c = ws.cell(r, j, v)
            c.font = BODY
            c.border = LINE
            c.alignment = Alignment(wrap_text=j == 8, vertical="top")
        if isinstance(rec.value, (int, float)):
            ws.cell(r, 3).number_format = NUM_FORMAT
        ws.cell(r, 9).number_format = "0.00"
        if urls.get(rec.doc_id):
            ws.cell(r, 11).hyperlink = urls[rec.doc_id]
    _widths(ws, [20, 14, 14, 8, 16, 10, 6, 50, 8, 8, 40])
    ws.freeze_panes = "C2"


# ---------- 工具 ----------

def _header(ws: Worksheet, row: int, values: list[str]) -> None:
    for j, v in enumerate(values, 1):
        c = ws.cell(row, j, v)
        c.font = HEAD
        c.fill = HEAD_FILL
        c.alignment = Alignment(vertical="center")


def _widths(ws: Worksheet, widths: list[int]) -> None:
    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = w
