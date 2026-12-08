import time

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("openpyxl")

from fastapi.testclient import TestClient  # noqa: E402

from .conftest import make_pdf  # noqa: E402


@pytest.fixture
def client():
    from interfaces.api import app

    return TestClient(app)


def wait(client, run_id, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        env = client.get(f"/api/runs/{run_id}").json()
        job = env["data"]["job"]
        if job and job["status"] != "running":
            assert job["status"] == "done", job
            return env
        time.sleep(0.1)
    raise AssertionError("后台任务超时")


def test_web_flow(client, tmp_path):
    assert client.get("/").status_code == 200
    run_id = client.post("/api/runs", json={"goal": "对比营业收入"}).json()["run_id"]

    files = [make_pdf(tmp_path / n, [f"{n} 年度报告", "营业收入 1,234.56 亿元 净利润 200 亿元"]) for n in ("a.pdf", "b.pdf")]
    env = client.post(f"/api/runs/{run_id}/upload",
                      files=[("files", (f.name, f.read_bytes(), "application/pdf")) for f in files]).json()
    assert env["ok"], env["error"]

    client.post(f"/api/runs/{run_id}/parse")
    env = wait(client, run_id)
    assert env["state"] == "schema_proposed"  # 解析后自动提议字段

    schema = client.get(f"/api/runs/{run_id}/schema").json()["data"]
    schema["fields"] = schema["fields"][:2]
    client.put(f"/api/runs/{run_id}/schema", json=schema)
    env = wait(client, run_id)
    assert env["state"] in ("needs_review", "reviewed")

    issues = client.get(f"/api/runs/{run_id}/issues").json()
    assert issues["ok"]
    if env["state"] == "needs_review":
        assert client.post(f"/api/runs/{run_id}/issues/accept-warnings").json()["state"] == "reviewed"

    page = client.get(f"/api/runs/{run_id}/pages/d1/2").json()
    assert "营业收入" in page["text"]
    assert client.get(f"/api/runs/{run_id}/pages/d9/1").status_code == 404

    client.post(f"/api/runs/{run_id}/report")
    wait(client, run_id)
    assert client.get(f"/api/runs/{run_id}/analysis").json()["data"]["simulated"] is True
    r = client.get(f"/api/runs/{run_id}/report.xlsx")
    assert r.status_code == 200 and r.content[:2] == b"PK"


def test_bad_run_id(client):
    assert client.get("/api/runs/..%2F..%2Fetc/report.xlsx").status_code == 404
    assert client.get("/api/runs/r_20260101_zzzz").json()["error"]["code"] == "RUN_NOT_FOUND"
