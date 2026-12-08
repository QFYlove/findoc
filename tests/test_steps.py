import json

import pytest

from core import llm, steps
from core.errors import FindocError
from core.net import check_url


def test_full_m1_flow(site):
    env = steps.new_run("对比年度报告中的营业收入")
    run_id = env["run_id"]
    assert env["ok"] and env["state"] == "created"

    env = steps.discover(run_id, [f"{site}/index.html"])
    assert env["ok"], env["error"]
    assert env["state"] == "discovered"
    data = env["data"]
    assert data["total"] == 7
    assert len(data["recommended"]) == 3
    titles = {c["id"]: c["title"] for c in data["candidates"]}
    # 推荐中不应出现 .doc
    assert all("旧格式" not in titles[cid] for cid in data["recommended"])
    assert env["next_actions"][0].startswith(f"findoc select {run_id}")

    env = steps.select(run_id, auto=True)
    assert env["ok"] and env["state"] == "documents_selected"
    assert [d["id"] for d in env["data"]["documents"]] == ["d1", "d2", "d3"]

    env = steps.parse(run_id)
    assert env["ok"], env["error"]
    assert env["state"] == "parsed"
    assert all(d["status"] == "parsed" for d in env["data"]["documents"])

    env = steps.status(run_id)
    assert env["data"]["decisions"][0]["by"] == "auto"


def test_direct_links_and_partial_failure(site):
    run_id = steps.new_run()["run_id"]
    env = steps.discover(run_id, [
        f"{site}/files/annual_2025.pdf",
        f"{site}/files/product.docx",
        f"{site}/files/scanned.pdf",
        f"{site}/empty.html",
    ])
    assert env["ok"]
    assert env["data"]["total"] == 3
    assert all(c["layer"] == "direct" for c in env["data"]["candidates"])
    assert any("没有找到文档" in w for w in env["warnings"])

    ids = [c["id"] for c in env["data"]["candidates"]]
    assert steps.select(run_id, ids, by="agent")["ok"]
    env = steps.parse(run_id)
    assert env["ok"]  # 一份失败不影响整体
    by_title = {d["title"]: d for d in env["data"]["documents"]}
    assert by_title["scanned.pdf"]["error"]["code"] == "SCANNED_PDF"
    assert by_title["product.docx"]["type"] == "docx"


def test_follow_detail_pages(site):
    run_id = steps.new_run()["run_id"]
    env = steps.discover(run_id, [f"{site}/list.html"])
    assert env["ok"], env["error"]
    titles = {c["url"].rsplit("/", 1)[-1]: c for c in env["data"]["candidates"]}
    assert set(titles) == {"annual_2025.pdf", "q3.pdf"}
    # 详情页里有完整标题时用它，只有无意义文件名时回退到列表页标题
    assert titles["annual_2025.pdf"]["title"] == "示例银行股份有限公司2025年年度报告"
    assert titles["q3.pdf"]["title"] == "2025年第三季度报告"
    assert titles["q3.pdf"]["layer"] == "follow"


def test_crawl_from_homepage(site):
    run_id = steps.new_run()["run_id"]
    env = steps.discover(run_id, [f"{site}/home.html"])
    assert env["ok"], env["error"]
    urls = {c["url"].rsplit("/", 1)[-1] for c in env["data"]["candidates"]}
    assert urls == {"annual_2025.pdf", "q3.pdf"}
    assert all(c["layer"] == "crawl" for c in env["data"]["candidates"])


def test_render_js_page(site, monkeypatch):
    from core.discover.render import Renderer

    monkeypatch.setenv("FINDOC_ENABLE_BROWSER", "auto")
    monkeypatch.setattr(Renderer, "_public", lambda self, url: True)  # 测试站点在本机
    probe = Renderer()
    if not probe.available:
        pytest.skip(probe.unavailable_reason)
    probe.close()

    run_id = steps.new_run()["run_id"]
    env = steps.discover(run_id, [f"{site}/spa.html"])
    assert env["ok"], env["error"]
    by_file = {c["url"].rsplit("/", 1)[-1]: c for c in env["data"]["candidates"]}
    assert by_file["annual_2025.pdf"]["title"] == "2025年年度报告"  # 脚本插入的链接
    assert "q3.pdf" in by_file  # 从接口响应中捕获
    assert all(c["layer"] == "render" for c in by_file.values())


def test_browser_disabled_warning(site):
    run_id = steps.new_run()["run_id"]
    env = steps.discover(run_id, [f"{site}/spa.html"])
    assert env["error"]["code"] == "NO_DOCUMENT_FOUND"


def test_no_document_found(site):
    run_id = steps.new_run()["run_id"]
    env = steps.discover(run_id, [f"{site}/empty.html"])
    assert not env["ok"]
    assert env["error"]["code"] == "NO_DOCUMENT_FOUND"
    assert env["state"] == "created"
    assert steps.status(run_id)["data"]["last_error"]["code"] == "NO_DOCUMENT_FOUND"


def test_upload(tmp_path):
    from .conftest import make_md, make_pdf

    run_id = steps.new_run()["run_id"]
    files = [str(make_pdf(tmp_path / "a.pdf", ["年度报告正文"])), str(make_md(tmp_path / "b.md"))]
    env = steps.upload(run_id, files)
    assert env["ok"] and env["state"] == "documents_selected"
    env = steps.parse(run_id)
    assert env["ok"] and [d["type"] for d in env["data"]["documents"]] == ["pdf", "md"]


def test_select_validation(site):
    run_id = steps.new_run()["run_id"]
    steps.discover(run_id, [f"{site}/index.html"])
    assert steps.select(run_id, ["c1", "c2", "c3", "c4"])["error"]["code"] == "INVALID_INPUT"
    assert steps.select(run_id, ["c99"])["error"]["code"] == "INVALID_INPUT"


def test_invalid_state_and_run_id():
    run_id = steps.new_run()["run_id"]
    assert steps.parse(run_id)["error"]["code"] == "INVALID_STATE"
    assert steps.status("../../etc")["error"]["code"] == "RUN_NOT_FOUND"


@pytest.mark.parametrize("url", ["file:///etc/passwd", "http://127.0.0.1/", "http://169.254.169.254/latest", "ftp://x.com/a"])
def test_ssrf_guard(url):
    with pytest.raises(FindocError) as e:
        check_url(url)
    assert e.value.code == "INVALID_URL"


def test_llm_record_and_replay(monkeypatch, tmp_path):
    from core import config

    monkeypatch.setattr(config, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(llm, "_call_live", lambda system, user, retries: {"recommended": [{"id": "c1", "reason": "录制"}]})
    monkeypatch.setenv("FINDOC_LLM_MODE", "live")
    monkeypatch.setenv("FINDOC_LLM_RECORD", "1")
    payload = {"goal": "x", "limit": 1, "candidates": []}
    first = llm.chat_json("rank", payload)

    monkeypatch.setenv("FINDOC_LLM_MODE", "replay")
    assert llm.chat_json("rank", payload) == first
    cassette = next((tmp_path / "tests" / "cassettes").glob("rank_*.json"))
    assert json.loads(cassette.read_text("utf-8"))["request"] == payload

    with pytest.raises(FindocError) as e:
        llm.chat_json("rank", {**payload, "goal": "未录制"})
    assert e.value.code == "LLM_ERROR"


def test_llm_live_without_key(monkeypatch):
    monkeypatch.setenv("FINDOC_LLM_MODE", "live")
    with pytest.raises(FindocError) as e:
        llm.chat_json("rank", {"goal": "", "limit": 3, "candidates": []})
    assert e.value.code == "LLM_AUTH"
