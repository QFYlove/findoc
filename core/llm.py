"""LLM 客户端。所有模型调用都经过 chat_json，支持 live / replay / fake 三种模式。

- live：调用 OpenAI 兼容接口（默认 DeepSeek）；FINDOC_LLM_RECORD=1 时录制到 tests/cassettes/
- replay：按请求内容哈希读取录制的响应，不联网
- fake：调用 FAKE_HANDLERS 中按任务注册的函数，返回格式合法但无业务意义的结果
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Callable

from .config import PROJECT_ROOT, get_settings
from .errors import FindocError

PROMPTS_DIR = PROJECT_ROOT / "core" / "prompts"

FakeHandler = Callable[[dict], dict]
FAKE_HANDLERS: dict[str, FakeHandler] = {}


def fake_handler(task: str) -> Callable[[FakeHandler], FakeHandler]:
    def register(fn: FakeHandler) -> FakeHandler:
        FAKE_HANDLERS[task] = fn
        return fn

    return register


def load_prompt(task: str) -> str:
    return (PROMPTS_DIR / f"{task}.md").read_text("utf-8")


def chat_json(task: str, payload: dict, *, max_retries: int = 2) -> dict:
    """以 core/prompts/{task}.md 为系统提示词、payload 为用户消息，返回模型输出的 JSON 对象。"""
    settings = get_settings()
    system = load_prompt(task)
    user = json.dumps(payload, ensure_ascii=False)
    mode = settings.llm_mode

    if mode == "fake":
        if task not in FAKE_HANDLERS:
            raise FindocError("LLM_ERROR", f"fake 模式下没有为 {task} 注册模拟结果")
        return FAKE_HANDLERS[task](payload)

    key = _cassette_key(task, settings.model, system, user)
    cassette = settings.cassettes_dir / f"{task}_{key}.json"

    if mode == "replay":
        if not cassette.exists():
            raise FindocError(
                "LLM_ERROR",
                f"replay 模式下找不到录制：{cassette.name}",
                "先用 FINDOC_LLM_MODE=live FINDOC_LLM_RECORD=1 跑一遍以录制响应",
            )
        return json.loads(cassette.read_text("utf-8"))["response"]

    if mode != "live":
        raise FindocError("INVALID_INPUT", f"未知的 FINDOC_LLM_MODE：{mode}")

    result = _call_live(system, user, max_retries)
    if settings.llm_record:
        _record(cassette, task, settings.model, payload, result)
    return result


def _call_live(system: str, user: str, max_retries: int) -> dict:
    import openai

    settings = get_settings()
    if not settings.api_key:
        raise FindocError("LLM_AUTH", "未设置 DEEPSEEK_API_KEY")
    client = openai.OpenAI(api_key=settings.api_key, base_url=settings.base_url, timeout=120.0)

    last_err = ""
    for _ in range(max_retries + 1):
        try:
            resp = client.chat.completions.create(
                model=settings.model,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                response_format={"type": "json_object"},
                temperature=0,
            )
        except openai.AuthenticationError:
            raise FindocError("LLM_AUTH", "API Key 无效或已过期")
        except openai.APIError as e:
            last_err = f"{type(e).__name__}: {e}"
            continue
        content = resp.choices[0].message.content or ""
        try:
            data = json.loads(content)
        except json.JSONDecodeError:
            last_err = "模型返回的不是合法 JSON"
            continue
        if isinstance(data, dict):
            return data
        last_err = "模型返回的 JSON 不是对象"
    raise FindocError("LLM_ERROR", f"模型调用失败（已重试 {max_retries} 次）：{last_err}")


def _cassette_key(task: str, model: str, system: str, user: str) -> str:
    h = hashlib.sha256("\x00".join([task, model, system, user]).encode("utf-8"))
    return h.hexdigest()[:16]


def _record(path: Path, task: str, model: str, payload: Any, response: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"task": task, "model": model, "request": payload, "response": response}
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
