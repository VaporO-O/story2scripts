import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from story2script.converter import DemoConverter
from story2script.main import app
from story2script.parser import parse_chapters
from story2script.yaml_export import screenplay_to_yaml

client = TestClient(app)

NOVEL = "第一章 开始\n林夏说：“出发吧。”\n第二章 转折\n雨落下来。\n第三章 结局\n太阳升起。"


def sample_yaml_text() -> str:
    chapters = parse_chapters(NOVEL)
    screenplay = DemoConverter().convert(chapters, title="测试故事", genre="剧情")
    return screenplay_to_yaml(screenplay)


def wait_for_agent_job(job_id: str, timeout: float = 10.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        response = client.get(f"/api/agent/runs/{job_id}")
        assert response.status_code == 200
        payload = response.json()
        if payload["status"] in {"succeeded", "failed"}:
            return payload
        time.sleep(0.05)
    raise AssertionError("Agent 任务超时未完成")


def test_agent_run_demo_succeeds():
    response = client.post(
        "/api/agent/runs",
        json={
            "yaml_text": sample_yaml_text(),
            "goal": "全场景达标",
            "mode": "demo",
            "threshold": 9.5,
            "max_steps": 8,
        },
    )
    assert response.status_code == 200
    start = response.json()
    assert start["status"] in {"queued", "running", "succeeded"}

    payload = wait_for_agent_job(start["job_id"])
    assert payload["status"] == "succeeded"
    assert payload["progress"] == 100

    result = payload["result"]
    agent_result = result["result"]
    assert agent_result["status"] == "unmet"
    assert agent_result["goal"] == "全场景达标"
    assert agent_result["parsed_goal"]["threshold"] == 9.5
    assert agent_result["plans"][0]["tasks"][-1]["tool"] == "verify"
    assert agent_result["verification"]["passed"] is False
    assert agent_result["verification"]["failing_scene_ids"]
    assert agent_result["trace"]
    assert agent_result["final_summary"]["avg_score"] >= agent_result["initial_summary"]["avg_score"]
    assert result["yaml_text"].startswith("schema_version:")
    assert result["report"] is not None


def test_agent_run_invalid_yaml_fails():
    response = client.post("/api/agent/runs", json={"yaml_text": "title: 不是剧本"})
    assert response.status_code == 200

    payload = wait_for_agent_job(response.json()["job_id"])
    assert payload["status"] == "failed"
    assert "YAML" in payload["error"]
    assert payload["result"] is None


def test_agent_run_unknown_job_returns_404():
    response = client.get("/api/agent/runs/does-not-exist")
    assert response.status_code == 404
    assert response.json()["detail"] == "Agent 任务不存在。"


def test_agent_sessions_listing(tmp_path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("AGENT_SESSION_DIR", str(tmp_path / "sessions"))

    empty = client.get("/api/agent/sessions")
    assert empty.status_code == 200
    assert empty.json()["sessions"] == []

    response = client.post(
        "/api/agent/runs",
        json={
            "yaml_text": sample_yaml_text(),
            "goal": "留档",
            "mode": "demo",
            "threshold": 9.5,
            "max_steps": 3,
            "save_session": True,
        },
    )
    payload = wait_for_agent_job(response.json()["job_id"])
    assert payload["status"] == "succeeded"
    session_id = payload["result"]["result"]["session_id"]
    assert session_id.startswith("ag-")

    listing = client.get("/api/agent/sessions")
    sessions = listing.json()["sessions"]
    assert [item["session_id"] for item in sessions] == [session_id]
    assert sessions[0]["goal"] == "留档"

    detail = client.get(f"/api/agent/sessions/{session_id}")
    assert detail.status_code == 200
    data = detail.json()
    assert data["session_id"] == session_id
    assert data["goal"] == "留档"
    assert data["yaml_text"].startswith("schema_version:")
    assert data["result"]["status"] == "budget_exhausted"
    assert data["report"] is not None

    missing = client.get("/api/agent/sessions/ag-missing")
    assert missing.status_code == 404
    assert "会话不存在" in missing.json()["detail"]


def test_agent_run_with_novel_text_builds_knowledge():
    response = client.post(
        "/api/agent/runs",
        json={
            "yaml_text": sample_yaml_text(),
            "mode": "demo",
            "threshold": 0.1,
            "novel_text": NOVEL,
        },
    )
    payload = wait_for_agent_job(response.json()["job_id"])

    assert payload["status"] == "succeeded"
    assert payload["result"]["result"]["status"] == "completed"


def test_agent_run_with_invalid_novel_text_fails():
    response = client.post(
        "/api/agent/runs",
        json={
            "yaml_text": sample_yaml_text(),
            "mode": "demo",
            "novel_text": "第一章 只有一章\n内容。",
        },
    )
    payload = wait_for_agent_job(response.json()["job_id"])

    assert payload["status"] == "failed"
    assert "知识库构建失败" in payload["error"]


def test_preview_and_auto_dispatch_preserve_team_result(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_SESSION_DIR", str(tmp_path))
    body = dict(yaml_text=sample_yaml_text(), goal="第一场加镜头，第二场加镜头",
                threshold=0.1, strategy="auto", save_session=True, budget={"max_calls": 0})
    route = client.post("/api/agent/route", json=body).json()
    assert route["selected"] == "team" and route["chapter_count"] == 2
    assert not list(tmp_path.glob("mag-*.json"))
    start = client.post("/api/agent/runs", json=body).json()
    data = wait_for_agent_job(start["job_id"])["result"]["result"]
    assert data["routing"] == route
    assert data["usage"]["calls"] == 0 and data["rounds_used"] > 0 and data["messages"]
    assert data["verification"]["passed"]
    restored = client.get("/api/agent/sessions/" + data["session_id"]).json()
    assert restored["result"] == data


def test_invalid_budget_is_rejected_before_queueing():
    response = client.post("/api/agent/runs", json={
        "yaml_text": sample_yaml_text(), "budget": {"max_calls": -1}
    })
    assert response.status_code == 422


def test_simulated_character_exit_returns_downstream_evidence():
    body = {
        "yaml_text": (Path(__file__).parents[1] / "examples/plot_agent.yaml").read_text(encoding="utf-8"),
        "change": dict(change_id="preview", instruction="离场", character_id="character-2",
                       effective_scene_id="scene-1", operation="exit"),
    }
    result = client.post("/api/agent/plot/simulate", json=body).json()
    assert result["affected_scene_ids"] == ["scene-2", "scene-3"]
    assert result["issues"][1]["checks"][0]["established_by"] == "handover-1"
    body["yaml_text"] = sample_yaml_text()
    assert client.post("/api/agent/plot/simulate", json=body).status_code == 422
