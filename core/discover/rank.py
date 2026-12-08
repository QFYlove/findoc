"""L5：从候选中推荐要处理的文档。先用启发式规则预排序，再交给 LLM 结合用户目标挑选。"""

from __future__ import annotations

import re

from ..llm import chat_json, fake_handler
from ..models import Candidate

LLM_POOL = 40  # 交给 LLM 的候选数上限

_KEYWORDS = ("年度报告", "年报", "半年度报告", "季度报告", "定期报告", "说明书", "招募", "公告",
             "产品", "费率", "披露", "财务", "报告", "report", "annual")
_PENALTY = ("摘要", "英文", "english", "更正", "取消", "提示性", "印刷版")
_TYPE_SCORE = {"pdf": 3.0, "docx": 2.0, "md": 2.0, "unknown": 0.5, "doc": -5.0}


def heuristic_score(c: Candidate, goal: str = "") -> float:
    return _TYPE_SCORE.get(c.type, 0.0) + text_score(f"{c.title} {c.context}", goal)


def text_score(text: str, goal: str = "") -> float:
    """按标题关键词、年份和用户目标打分，用于预排序。"""
    text = text.lower()
    score = min(sum(2.0 for k in _KEYWORDS if k in text), 6.0)
    score -= sum(1.5 for k in _PENALTY if k in text)
    years = [int(y) for y in re.findall(r"(20\d{2})", text)]
    if years:
        score += min(max(max(years) - 2015, 0) * 0.3, 4.0)
    if goal:
        # 中文按二元组粗略匹配目标关键词
        grams = {goal[i:i + 2] for i in range(len(goal) - 1) if not re.search(r"\s", goal[i:i + 2])}
        score += min(sum(0.5 for g in grams if g.lower() in text), 4.0)
    return score


def rank(candidates: list[Candidate], goal: str, limit: int) -> list[str]:
    """标记推荐的候选并填写理由，返回推荐的 id 列表。"""
    if len(candidates) <= limit:
        for c in candidates:
            c.recommended = True
            c.reason = "候选文档不超过上限，全部推荐"
        return [c.id for c in candidates]

    ordered = sorted(candidates, key=lambda c: heuristic_score(c, goal), reverse=True)
    pool = [c for c in ordered if c.type != "doc"][:LLM_POOL]
    by_id = {c.id: c for c in candidates}

    result = chat_json("rank", {
        "goal": goal or "（用户未填写目标，请选择最值得对比的文档）",
        "limit": limit,
        "candidates": [
            {"id": c.id, "title": c.title, "type": c.type, "url": c.url, "context": c.context}
            for c in pool
        ],
    })

    picked: list[str] = []
    for item in result.get("recommended", []):
        cid = str(item.get("id", ""))
        if cid in by_id and cid not in picked and len(picked) < limit:
            picked.append(cid)
            by_id[cid].reason = str(item.get("reason", ""))[:200]
    # 模型认为不相关的文档不补齐，宁可少推荐，由调用方提示用户
    for cid in picked:
        by_id[cid].recommended = True
    return picked


@fake_handler("rank")
def _fake_rank(payload: dict) -> dict:
    return {"recommended": [
        {"id": c["id"], "reason": "【模拟数据】按启发式规则选择"}
        for c in payload["candidates"][: payload["limit"]]
    ]}
