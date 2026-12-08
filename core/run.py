from __future__ import annotations

import json
import re
import secrets
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import get_settings
from .errors import FindocError
from .models import RunMeta

# 状态 → 下一步可执行的命令（{run} 会被替换为 run_id）
NEXT_ACTIONS: dict[str, list[str]] = {
    "created": [
        "findoc discover {run} URL [URL...]",
        "findoc upload {run} FILE [FILE...]",
    ],
    "discovered": [
        "findoc select {run} ID [ID...]",
        "findoc select {run} --auto",
    ],
    "documents_selected": ["findoc parse {run}"],
    "parsed": ["findoc schema propose {run}"],
    "schema_proposed": [
        "findoc schema confirm {run}",
        "findoc schema confirm {run} --file SCHEMA.json",
    ],
    "schema_confirmed": ["findoc extract {run}"],
    "needs_review": [
        "findoc issues {run}",
        "findoc resolve {run} ISSUE --action accept|edit|discard [--value V] --note TEXT",
    ],
    "reviewed": ["findoc report {run}"],
    "reported": [],
}

# 每个产物由哪一步生成；重新执行某一步时，删除其后的产物
DOWNSTREAM = ["schema_proposed.json", "schema.json", "records.json", "issues.json", "analysis.json", "report.xlsx"]

_RUN_ID = re.compile(r"^r_\d{8}_[0-9a-f]{4}$")


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


class Run:
    def __init__(self, meta: RunMeta, root: Path):
        self.meta = meta
        self.root = root

    # ---------- 生命周期 ----------

    @classmethod
    def create(cls, goal: str = "") -> "Run":
        runs_dir = get_settings().runs_dir
        run_id = f"r_{datetime.now():%Y%m%d}_{secrets.token_hex(2)}"
        root = runs_dir / run_id
        root.mkdir(parents=True, exist_ok=False)
        ts = now()
        run = cls(RunMeta(id=run_id, state="created", goal=goal, created_at=ts, updated_at=ts), root)
        run.save()
        return run

    @classmethod
    def load(cls, run_id: str) -> "Run":
        # run_id 会拼进路径，必须先校验格式
        if not _RUN_ID.match(run_id):
            raise FindocError("RUN_NOT_FOUND", f"run_id 格式不正确：{run_id}")
        root = get_settings().runs_dir / run_id
        meta_path = root / "run.json"
        if not meta_path.exists():
            raise FindocError("RUN_NOT_FOUND", f"找不到运行 {run_id}")
        meta = RunMeta.model_validate_json(meta_path.read_text("utf-8"))
        return cls(meta, root)

    def save(self) -> None:
        self.meta.updated_at = now()
        self._write_text("run.json", self.meta.model_dump_json(indent=2))

    # ---------- 状态 ----------

    def require(self, *states: str) -> None:
        if self.meta.state not in states:
            raise FindocError(
                "INVALID_STATE",
                f"当前状态为 {self.meta.state}，此步骤需要状态 {' / '.join(states)}",
            )

    def advance(self, state: str) -> None:
        self.meta.state = state
        self.meta.last_error = None
        self.save()

    def next_actions(self) -> list[str]:
        return [a.format(run=self.meta.id) for a in NEXT_ACTIONS.get(self.meta.state, [])]

    def invalidate_after(self, name: str) -> None:
        """删除 name 之后（不含 name）的产物，例如修改字段方案后，旧的提取结果作废。"""
        for later in DOWNSTREAM[DOWNSTREAM.index(name) + 1:]:
            self.path(later).unlink(missing_ok=True)

    def progress(self, message: str) -> None:
        """Web 后台任务的进度提示。"""
        if self.meta.job and self.meta.job.get("status") == "running":
            self.meta.job["message"] = message
            self.save()

    # ---------- 产物读写 ----------

    def path(self, name: str) -> Path:
        return self.root / name

    def write_json(self, name: str, data: Any) -> None:
        self._write_text(name, json.dumps(data, ensure_ascii=False, indent=2))

    def read_json(self, name: str) -> Any:
        p = self.path(name)
        if not p.exists():
            raise FindocError("INVALID_STATE", f"缺少产物 {name}，请先执行前面的步骤")
        return json.loads(p.read_text("utf-8"))

    def _write_text(self, name: str, text: str) -> None:
        p = self.path(name)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(text, "utf-8")
        tmp.replace(p)  # 原子替换，避免中断时留下半个文件
