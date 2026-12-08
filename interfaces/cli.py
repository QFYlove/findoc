"""findoc 命令行。所有命令支持 --json，输出 core.steps 的统一信封。"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import List, Optional

import typer

from core import steps

app = typer.Typer(add_completion=False, no_args_is_help=True, help="多来源金融文档数据提取")

JsonOpt = typer.Option(False, "--json", help="输出 JSON（供脚本和 agent 使用）")


def emit(env: dict, as_json: bool, render=None) -> None:
    if as_json:
        print(json.dumps(env, ensure_ascii=False, indent=2))
    else:
        if env["ok"]:
            if render:
                render(env["data"])
        else:
            err = env["error"]
            typer.secho(f"错误 [{err['code']}] {err['message']}", fg="red", err=True)
            if err.get("suggestion"):
                typer.echo(f"建议：{err['suggestion']}", err=True)
        for w in env.get("warnings", []):
            typer.secho(f"注意：{w}", fg="yellow")
        if env.get("run_id"):
            typer.echo(f"\n运行 {env['run_id']} · 状态 {env['state']}")
        for a in env.get("next_actions", []):
            typer.echo(f"  下一步：{a}")
    if not env["ok"]:
        sys.exit(1)


@app.command()
def new(goal: str = typer.Option("", "--goal", help="一句话描述想提取、对比什么"), as_json: bool = JsonOpt):
    """创建一次运行。"""
    emit(steps.new_run(goal), as_json)


@app.command()
def discover(run_id: str, urls: List[str], as_json: bool = JsonOpt):
    """从链接中发现文档。"""

    def render(d: dict) -> None:
        typer.echo(f"找到 {d['total']} 份候选文档：\n")
        for c in d["candidates"][:30]:
            mark = typer.style("★", fg="green") if c["recommended"] else " "
            typer.echo(f" {mark} {c['id']:>4}  [{c['type']}] {c['title']}")
            if c["recommended"] and c["reason"]:
                typer.echo(f"         {c['reason']}")
        if d["total"] > 30:
            typer.echo(f"   ……其余 {d['total'] - 30} 份见 --json 输出")

    emit(steps.discover(run_id, urls), as_json, render)


@app.command()
def select(
    run_id: str,
    ids: Optional[List[str]] = typer.Argument(None),
    auto: bool = typer.Option(False, "--auto", help="采用 AI 推荐"),
    by: str = typer.Option("human", "--by", help="决策者：human / agent"),
    as_json: bool = JsonOpt,
):
    """选择要处理的文档（最多 3 份）。"""
    if by not in ("human", "agent"):
        raise typer.BadParameter("--by 只能是 human 或 agent")
    emit(steps.select(run_id, ids or [], auto=auto, by=by), as_json, _render_docs)


@app.command()
def upload(run_id: str, files: List[str], as_json: bool = JsonOpt):
    """直接上传本地文档（最多 3 份），跳过发现。"""
    emit(steps.upload(run_id, files), as_json, _render_docs)


@app.command()
def parse(run_id: str, as_json: bool = JsonOpt):
    """下载并解析选中的文档。"""
    emit(steps.parse(run_id), as_json, _render_docs)


@app.command()
def status(run_id: str, as_json: bool = JsonOpt):
    """查看运行状态。"""

    def render(d: dict) -> None:
        if d["goal"]:
            typer.echo(f"目标：{d['goal']}")
        _render_docs(d)
        if d["last_error"]:
            typer.secho(f"上次错误：[{d['last_error']['code']}] {d['last_error']['message']}", fg="red")

    emit(steps.status(run_id), as_json, render)


schema_app = typer.Typer(no_args_is_help=True, help="字段方案")
app.add_typer(schema_app, name="schema")


@schema_app.command("propose")
def schema_propose(run_id: str, as_json: bool = JsonOpt):
    """AI 阅读文档后提议字段方案。"""
    emit(steps.propose_schema(run_id), as_json, _render_schema)


@schema_app.command("confirm")
def schema_confirm(
    run_id: str,
    file: Optional[Path] = typer.Option(None, "--file", help="修改后的字段方案 JSON；不填则采用提议版"),
    by: str = typer.Option("human", "--by", help="决策者：human / agent"),
    as_json: bool = JsonOpt,
):
    """确认字段方案。"""
    _check_by(by)
    data = None
    if file is not None:
        try:
            data = json.loads(file.read_text("utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            raise typer.BadParameter(f"无法读取 {file}：{e}")
    emit(steps.confirm_schema(run_id, data, by=by), as_json, _render_schema)


@app.command()
def extract(run_id: str, as_json: bool = JsonOpt):
    """AI 提取数据，并完成清洗与校验。"""
    emit(steps.extract(run_id), as_json, _render_summary)


@app.command()
def issues(
    run_id: str,
    level: Optional[str] = typer.Option(None, "--level", help="error / warning"),
    all_: bool = typer.Option(False, "--all", help="包含已处理的问题"),
    as_json: bool = JsonOpt,
):
    """列出待复核的问题。"""

    def render(d: dict) -> None:
        for i in d["issues"]:
            color = "red" if i["level"] == "error" else "yellow"
            typer.secho(f"{i['id']:>4}  {'错误' if i['level'] == 'error' else '警告'}  {i['code']}", fg=color)
            typer.echo(f"      {i['message']}")
            rec = i.get("record")
            if rec and rec["quote"]:
                typer.echo(f"      引用（第 {rec['page']} 页）：{rec['quote'][:80]}")
            if i["resolution"]:
                typer.echo(f"      已处理：{i['resolution']['action']} by {i['resolution']['by']}")
        _render_summary(d)

    emit(steps.list_issues(run_id, level, include_resolved=all_), as_json, render)


@app.command()
def resolve(
    run_id: str,
    issue_id: Optional[str] = typer.Argument(None),
    action: str = typer.Option(..., "--action", help="accept / edit / discard"),
    value: Optional[str] = typer.Option(None, "--value", help="edit 时的新值，单位与字段方案一致"),
    note: str = typer.Option("", "--note", help="处理理由"),
    by: str = typer.Option("human", "--by", help="决策者：human / agent"),
    all_warnings: bool = typer.Option(False, "--all-warnings", help="批量确认所有未处理的警告"),
    as_json: bool = JsonOpt,
):
    """处理一个复核问题。"""
    _check_by(by)
    if not issue_id and not all_warnings:
        raise typer.BadParameter("请指定问题编号，或使用 --all-warnings")
    emit(steps.resolve(run_id, issue_id, action, value, note, by=by, all_warnings=all_warnings), as_json,
         _render_summary)


@app.command()
def report(run_id: str, as_json: bool = JsonOpt):
    """分析数据并生成 Excel 报告。"""

    def render(d: dict) -> None:
        typer.echo(f"报告：{d['report_path']}")
        for h in d["highlights"]:
            typer.echo(f"  · {h}")

    emit(steps.report(run_id), as_json, render)


@app.command("run")
def run_cmd(
    urls: Optional[List[str]] = typer.Argument(None),
    goal: str = typer.Option("", "--goal"),
    file: Optional[List[str]] = typer.Option(None, "--file", help="改用本地文件（可多次指定）"),
    auto: bool = typer.Option(False, "--auto", help="确认全自动处理：采用 AI 推荐的文档和字段，自动确认警告"),
    as_json: bool = JsonOpt,
):
    """一键跑完整个流程。遇到错误级问题会停在 needs_review。"""
    if not auto:
        raise typer.BadParameter("一键模式会自动做所有决定，请加 --auto 确认")
    if not urls and not file:
        raise typer.BadParameter("请提供链接或 --file")

    def render(d: dict) -> None:
        if "report_path" in d:
            typer.echo(f"报告：{d['report_path']}")
            for h in d["highlights"]:
                typer.echo(f"  · {h}")
        else:
            typer.echo(f"有 {d['counts']['error']} 个错误需要复核，执行 findoc issues 查看")

    emit(steps.run_all(urls or [], goal, files=file), as_json, render)


def _check_by(by: str) -> None:
    if by not in ("human", "agent"):
        raise typer.BadParameter("--by 只能是 human 或 agent")


def _render_schema(d: dict) -> None:
    typer.echo(f"文档类型：{d['doc_type']}")
    for f in d["fields"]:
        req = "" if f["required"] else "（可选）"
        typer.echo(f"  {f['key']:<28} {f['name']}{req}  [{f['type']}{' ' + f['unit'] if f['unit'] else ''}]")
        if f["description"]:
            typer.echo(f"  {'':<28} {f['description']}")
    for r in d["rules"]:
        typer.echo(f"  规则：{r['expr']}")


def _render_summary(d: dict) -> None:
    if "records" in d:
        typer.echo(f"数据 {d['found']}/{d['records']} 项已找到")
    s = d.get("counts")
    if s:
        typer.echo(f"待处理：错误 {s['error']}，警告 {s['warning']}；已处理 {s['resolved']}")


def _render_docs(d: dict) -> None:
    for doc in d.get("documents", []):
        extra = f"{doc['pages']} 页" if doc.get("pages") else ""
        line = f"  {doc['id']}  [{doc['type']}] {doc['title']}  {doc['status']} {extra}"
        if doc.get("error"):
            typer.secho(f"{line}  {doc['error']['message']}", fg="red")
        else:
            typer.echo(line)


if __name__ == "__main__":
    app()
