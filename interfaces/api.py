"""HTTP API，同时托管 web/ 下的页面。

耗时步骤（discover / parse / propose / extract / report）在后台线程执行，接口立即返回；
前端轮询 GET /api/runs/{id}，读取 job 字段获取进度。返回体与 CLI 的 JSON 信封相同。

启动：uv run findoc-web  （默认 http://127.0.0.1:8000）
"""

from __future__ import annotations

import shutil
import tempfile
import threading
from pathlib import Path
from typing import Callable

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from core import steps
from core.config import PROJECT_ROOT, get_settings
from core.errors import FindocError
from core.run import Run, now

app = FastAPI(title="findoc", docs_url="/api/docs", openapi_url="/api/openapi.json")
WEB_DIR = PROJECT_ROOT / "web"

_busy: set[str] = set()
_busy_lock = threading.Lock()


# ---------- 工具 ----------

def _load(run_id: str) -> Run:
    try:
        return Run.load(run_id)
    except FindocError as e:
        raise HTTPException(404, e.message)


def _reply(env: dict) -> JSONResponse:
    return JSONResponse(env)


def _background(run_id: str, step: str, fn: Callable[[], dict]) -> JSONResponse:
    """在后台线程执行步骤。同一运行同时只允许一个任务。"""
    with _busy_lock:
        if run_id in _busy:
            run = _load(run_id)
            return _reply(steps.envelope(run, error=FindocError("INVALID_STATE", "该运行正在处理中，请稍候")))
        _busy.add(run_id)
    run = _load(run_id)
    run.meta.job = {"step": step, "status": "running", "message": "", "started_at": now(), "finished_at": None}
    run.save()

    def work() -> None:
        try:
            env = fn()
        except Exception as e:  # 未预期的异常也要结束任务，否则前端会一直等待
            env = {"ok": False, "error": {"code": "INTERNAL", "message": f"{type(e).__name__}: {e}", "suggestion": ""},
                   "warnings": []}
        finally:
            with _busy_lock:
                _busy.discard(run_id)
        r = Run.load(run_id)
        r.meta.job = {"step": step, "status": "done" if env["ok"] else "failed", "message": "",
                      "started_at": run.meta.job["started_at"], "finished_at": now(),
                      "error": env.get("error"), "warnings": env.get("warnings", [])}
        r.save()

    threading.Thread(target=work, daemon=True).start()
    return _reply(steps.envelope(_load(run_id), {"job": "started"}))


# ---------- 运行 ----------

class NewRun(BaseModel):
    goal: str = ""


class Urls(BaseModel):
    urls: list[str]


class Select(BaseModel):
    ids: list[str]


class ResolveBody(BaseModel):
    action: str
    value: str | None = None
    note: str = ""


@app.post("/api/runs")
def create_run(body: NewRun):
    return _reply(steps.new_run(body.goal[:200]))


@app.get("/api/runs/{run_id}")
def get_run(run_id: str):
    return _reply(steps.status(run_id))


@app.post("/api/runs/{run_id}/discover")
def discover(run_id: str, body: Urls):
    urls = [u.strip() for u in body.urls if u.strip()][:10]
    return _background(run_id, "discover", lambda: steps.discover(run_id, urls))


@app.get("/api/runs/{run_id}/candidates")
def candidates(run_id: str):
    run = _load(run_id)
    try:
        return _reply(steps.envelope(run, {"candidates": run.read_json("candidates.json")}))
    except FindocError as e:
        return _reply(steps.envelope(run, error=e))


@app.post("/api/runs/{run_id}/select")
def select(run_id: str, body: Select):
    return _reply(steps.select(run_id, body.ids))


@app.post("/api/runs/{run_id}/upload")
async def upload(run_id: str, files: list[UploadFile] = File(...)):
    limit = get_settings().max_file_bytes
    tmp = Path(tempfile.mkdtemp(prefix="findoc-upload-"))
    try:
        paths = []
        for n, f in enumerate(files[: get_settings().max_documents]):
            # 只取文件名的最后一段，防止路径穿越
            name = Path(f.filename or f"file{n}").name or f"file{n}"
            dest = tmp / str(n) / name
            dest.parent.mkdir()
            size = 0
            with dest.open("wb") as out:
                while chunk := await f.read(1 << 20):
                    size += len(chunk)
                    if size > limit:
                        return _reply(steps.envelope(_load(run_id), error=FindocError("FILE_TOO_LARGE", f"{name} 超过 50MB 上限")))
                    out.write(chunk)
            paths.append(str(dest))
        return _reply(steps.upload(run_id, paths))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@app.post("/api/runs/{run_id}/parse")
def parse(run_id: str):
    # 解析完成后直接提议字段，前端少一次等待
    def chain() -> dict:
        env = steps.parse(run_id)
        return steps.propose_schema(run_id) if env["ok"] else env

    return _background(run_id, "parse", chain)


@app.post("/api/runs/{run_id}/schema/propose")
def propose(run_id: str):
    return _background(run_id, "propose", lambda: steps.propose_schema(run_id))


@app.get("/api/runs/{run_id}/schema")
def get_schema(run_id: str):
    run = _load(run_id)
    name = "schema.json" if run.path("schema.json").exists() else "schema_proposed.json"
    try:
        return _reply(steps.envelope(run, run.read_json(name), warnings=run.meta.warnings))
    except FindocError as e:
        return _reply(steps.envelope(run, error=e))


@app.put("/api/runs/{run_id}/schema")
def confirm_schema(run_id: str, body: dict):
    """确认字段方案并开始提取。"""
    env = steps.confirm_schema(run_id, body or None)
    if not env["ok"]:
        return _reply(env)
    return _background(run_id, "extract", lambda: steps.extract(run_id))


@app.get("/api/runs/{run_id}/issues")
def issues(run_id: str):
    return _reply(steps.list_issues(run_id, include_resolved=True))


@app.patch("/api/runs/{run_id}/issues/{issue_id}")
def resolve(run_id: str, issue_id: str, body: ResolveBody):
    return _reply(steps.resolve(run_id, issue_id, body.action, body.value, body.note[:500]))


@app.post("/api/runs/{run_id}/issues/accept-warnings")
def accept_warnings(run_id: str):
    return _reply(steps.resolve(run_id, None, "accept", note="批量确认", all_warnings=True))


@app.get("/api/runs/{run_id}/pages/{doc_id}/{page}")
def page_text(run_id: str, doc_id: str, page: int):
    run = _load(run_id)
    if not any(d.id == doc_id for d in run.meta.documents):
        raise HTTPException(404, "没有该文档")
    try:
        parsed = run.read_json(f"parsed/{doc_id}.json")
    except FindocError as e:
        raise HTTPException(404, e.message)
    p = next((p for p in parsed["pages"] if p["page"] == page), None)
    if p is None:
        raise HTTPException(404, "没有该页")
    return {"page": page, "text": p["text"]}


@app.post("/api/runs/{run_id}/report")
def report(run_id: str):
    return _background(run_id, "report", lambda: steps.report(run_id))


@app.get("/api/runs/{run_id}/analysis")
def analysis(run_id: str):
    run = _load(run_id)
    try:
        return _reply(steps.envelope(run, run.read_json("analysis.json")))
    except FindocError as e:
        return _reply(steps.envelope(run, error=e))


@app.get("/api/runs/{run_id}/report.xlsx")
def download(run_id: str):
    run = _load(run_id)
    path = run.path("report.xlsx")
    if not path.exists():
        raise HTTPException(404, "报告尚未生成")
    return FileResponse(path, filename=f"findoc-{run_id}.xlsx",
                        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")


def main() -> None:
    import argparse

    import uvicorn

    parser = argparse.ArgumentParser(description="findoc Web 界面")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    uvicorn.run(app, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
