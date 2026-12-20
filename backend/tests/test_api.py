"""Tests for REST API routes."""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient

from app.agents import graph
from app.api import routes
from app.audit.logger import get_recent_events
from app.main import create_app
from app.security.approval_gate import ApprovalGate
from app.security.accounts import find_project
from app.security.permissions import RiskLevel


@pytest.fixture(autouse=True)
def task_store(monkeypatch):
    from sse_starlette.sse import AppStatus

    monkeypatch.setattr(routes, "_tasks", {})
    monkeypatch.setattr(routes, "_task_refs", {})
    monkeypatch.setattr(AppStatus, "should_exit_event", None, raising=False)


CREDENTIALS = {"username": "test-api", "password": "test-password"}


@pytest.fixture
def client(client):
    response = client.post("/api/v1/auth/register", json=CREDENTIALS)
    assert response.status_code == 201
    client.project = find_project(response.json()["id"])[1]
    return client


@pytest.fixture
async def api():
    async with AsyncClient(transport=ASGITransport(app=create_app()), base_url="http://test") as client:
        response = await client.post("/api/v1/auth/register", json=CREDENTIALS)
        assert response.status_code == 201
        client.uid = response.json()["id"]
        client.project = find_project(client.uid)[1]
        yield client
    await routes.shutdown_tasks()


async def submit(api, task="分析项目", **options):
    response = await api.post("/api/v1/tasks", json={"task": task, **options})
    assert response.status_code == 201
    return "/api/v1/tasks/" + response.json()["task_id"]


async def events(api, url):
    async with asyncio.timeout(5):
        response = await api.get(url + "/stream")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    frames = []
    for block in response.text.replace("\r\n", "\n").split("\n\n"):
        if not block or block.startswith(":"):
            continue
        frame = dict(line.split(": ", 1) for line in block.splitlines())
        frames.append((frame["event"], json.loads(frame["data"]), frame.get("id")))
    return frames


async def pending_request(api, url):
    async with asyncio.timeout(5):
        while True:
            status = (await api.get(url)).json()
            assert status["status"] == "running", status
            for approval in status["approvals"]:
                if approval["status"] == "pending":
                    return approval
            await asyncio.sleep(0.01)


class TestHealth:
    def test_health(self, client):
        resp = client.get("/health")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "ok"
        assert "version" in data
        assert "provider" in data
        assert "model" in data


class TestTaskCreation:
    def test_create_task_returns_201(self, client):
        resp = client.post("/api/v1/tasks", json={
            "task": "Fix the bug",
            "workspace_root": ".",
        })
        assert resp.status_code == 201
        data = resp.json()
        assert data["status"] == "running"
        assert data["task_id"].startswith("task-")

    def test_create_task_empty_rejected(self, client):
        resp = client.post("/api/v1/tasks", json={"task": ""})
        assert resp.status_code == 422

    def test_create_task_with_options(self, client):
        resp = client.post("/api/v1/tasks", json={
            "task": "Add docstrings",
            "workspace_root": ".",
            "auto_approve_risk": "medium",
            "max_iterations": 10,
            "use_orchestrator": False,
        })
        assert resp.status_code == 201

    def test_create_task_without_workspace_uses_default(self, client):
        resp = client.post("/api/v1/tasks", json={"task": "Simple task"})
        assert resp.status_code == 201


class TestTaskStatus:
    def test_get_nonexistent_task(self, client):
        resp = client.get("/api/v1/tasks/nonexistent")
        assert resp.status_code == 404

    def test_get_task_after_creation(self, client):
        resp = client.post("/api/v1/tasks", json={"task": "Status check test"})
        task_id = resp.json()["task_id"]

        resp2 = client.get(f"/api/v1/tasks/{task_id}")
        assert resp2.status_code == 200
        data = resp2.json()
        assert data["task_id"] == task_id
        assert data["status"] in ("running", "completed", "failed")

    def test_list_tasks(self, client):
        client.post("/api/v1/tasks", json={"task": "Task A"})
        client.post("/api/v1/tasks", json={"task": "Task B"})

        resp = client.get("/api/v1/tasks")
        assert resp.status_code == 200
        data = resp.json()
        assert isinstance(data, list)
        assert len(data) >= 2


class TestSSEStream:
    async def test_stream_nonexistent_task(self, api):
        resp = await api.get("/api/v1/tasks/nonexistent/stream")
        assert resp.status_code == 404

    async def test_stream_headers_are_sse(self, api):
        url = await submit(api)
        frames = await events(api, url)
        assert frames[-1][0] == "done"
        assert len(set(f[2] for f in frames)) == len(frames)
        assert frames == await events(api, url)


class TestApproval:
    def test_approve_nonexistent_task(self, client):
        resp = client.post("/api/v1/tasks/nonexistent/approve", json={
            "approval_id": "apr-0001",
            "action": "approve",
        })
        assert resp.status_code == 404

    def test_approve_invalid_action(self, client):
        resp = client.post("/api/v1/tasks", json={"task": "Approval test"})
        task_id = resp.json()["task_id"]

        resp2 = client.post(f"/api/v1/tasks/{task_id}/approve", json={
            "approval_id": "apr-fake",
            "action": "invalid",
        })
        # Could be 400 (invalid action) or 404 (approval not found)
        assert resp2.status_code in (400, 404)


class TestFollowUp:
    def test_followup_of_unknown_task_404(self, client):
        resp = client.post("/api/v1/tasks", json={
            "task": "追问一个问题",
            "followup_of": "task-nonexistent",
        })
        assert resp.status_code == 404

    def test_build_followup_task_injects_previous_report(self):
        from app.api.routes import _build_followup_task

        previous = {
            "task": "分析项目结构",
            "result": {"final_summary": "# 报告\n项目包含 3 个模块。"},
        }
        text = _build_followup_task("模块 A 的职责是什么？", previous)
        assert "分析项目结构" in text
        assert "项目包含 3 个模块" in text
        assert "模块 A 的职责是什么？" in text

    def test_create_followup_after_task(self, client):
        resp = client.post("/api/v1/tasks", json={"task": "分析这个项目"})
        assert resp.status_code == 201
        first_id = resp.json()["task_id"]

        resp2 = client.post("/api/v1/tasks", json={
            "task": "它用了什么数据库？",
            "followup_of": first_id,
        })
        assert resp2.status_code == 201
        assert resp2.json()["task_id"] != first_id


class TestBrowse:
    def test_browse_lists_subdirectories(self, client):
        (client.project / "sub_a").mkdir()
        (client.project / "sub_b").mkdir()
        (client.project / "file.txt").write_text("x")
        resp = client.get("/api/v1/browse")
        assert resp.status_code == 200
        data = resp.json()
        assert not data["path"]
        assert {e["name"] for e in data["entries"]} == {"sub_a", "sub_b"}

    def test_browse_root_without_path(self, client):
        resp = client.get("/api/v1/browse")
        assert resp.status_code == 200
        data = resp.json()
        assert "entries" in data
        assert "parent" in data

    def test_browse_invalid_path(self, client):
        resp = client.get(
            "/api/v1/browse",
            params={"path": "Z:\\definitely\\not\\a\\real\\dir"},
        )
        assert resp.status_code == 400


class TestTaskExecution:
    async def test_full_task_lifecycle(self, api, tmp_path):
        (api.project / "sample.py").write_text("n = 1\n")
        url = await submit(api)
        frames = await events(api, url)
        assert [f[0] for f in frames if f[0] in ("done", "error")] == ["done"]
        detail = (await api.get(url)).json()
        assert detail["status"] == "completed"
        assert detail["outcome"] == "degraded"
        assert "sample.py" in detail["final_summary"]
        assert detail["tool_results"] == [data for kind, data, _ in frames if kind == "tool_call"]
        assert detail["tool_results"][0]["tool"] == "list_files"
        from app.config import account_id
        token = account_id.set(api.uid)
        try:
            logs = [e for e in get_recent_events() if e["event_type"] == "tool_call"]
        finally:
            account_id.reset(token)
        assert logs and all(e["extra"]["task_id"] == detail["task_id"] for e in logs)

    @pytest.mark.parametrize("action, status", [("approve", "approved"), ("reject", "rejected")])
    @pytest.mark.parametrize("multi", [True, False])
    async def test_approvals(self, api, monkeypatch, action, status, multi):
        monkeypatch.setattr("app.tools.run_tests.run_account_tests",
                            AsyncMock(return_value=(0, b"1 passed", b"")))
        (api.project / "README.md").write_text("test\n")
        (api.project / "test_example.py").write_text("def test_ok(): assert True\n")
        url = await submit(api, "Fix main.py", use_orchestrator=multi)
        approval = await pending_request(api, url)
        assert approval["tool_name"] == approval["tool"] == "run_tests"
        assert approval["risk_level"] == approval["risk"] == "medium"
        answer = {"approval_id": approval["id"], "action": action}
        ack = await api.post(url + "/approve", json=answer)
        assert ack.json()["approval"]["status"] == status
        assert (await api.post(url + "/approve", json=answer)).status_code == 404
        frames = await events(api, url)
        assert [d["status"] for event, d, _ in frames if event.startswith("approval_")] == [
            "pending", status,
        ]
        detail = (await api.get(url)).json()
        assert detail["approvals"] == [ack.json()["approval"]]
        assert [event for event, *_ in frames if event in ("done", "error")] == [
            "done" if action == "approve" else "error"
        ]
        assert detail["tool_results"][-1]["success"] == (action == "approve")

    async def test_gate_timeout(self, api, monkeypatch):
        monkeypatch.setattr(
            routes, "ApprovalGate", lambda **kw: ApprovalGate(timeout_seconds=0.02, **kw)
        )
        url = await submit(api, "Fix main.py")
        frames = await events(api, url)
        detail = (await api.get(url)).json()
        assert detail["status"] == "failed"
        assert "timed out" in detail["error"]
        assert detail["approvals"][0]["status"] == "rejected"
        assert [e for e, *_ in frames].count("approval_resolved") == 1
        assert frames[-1][0] == "error"

    async def test_failure_preserved(self, api, monkeypatch):
        from app.agents.repo_analyst import RepoAnalyst

        monkeypatch.setattr(RepoAnalyst, "run", AsyncMock(side_effect=RuntimeError("demo-error")))
        url = await submit(api)
        frames = await events(api, url)
        assert [(e, d.get("message")) for e, d, _ in frames if e in ("done", "error")] == [
            ("error", "demo-error"),
        ]
        detail = (await api.get(url)).json()
        assert detail["status"] == "failed"
        assert detail["error"] == "demo-error"
        assert detail["phases"][0]["status"] == "failed"

    async def test_task_timeout_rejects_pending(self, api, monkeypatch):
        monkeypatch.setattr(routes, "TASK_EXECUTION_TIMEOUT", 0.5)
        url = await submit(api, "Fix main.py")
        approval = await pending_request(api, url)
        frames = await events(api, url)
        detail = (await api.get(url)).json()
        assert detail["approvals"][0]["status"] == "rejected"
        assert [e for e, *_ in frames if e in ("done", "error")] == ["error"]
        assert "timed out" in detail["error"]
        response = await api.post(url + "/approve", json={"approval_id": approval["id"], "action": "approve"})
        assert response.status_code == 404

    async def test_defaults_and_overrides(self, api, test_settings, monkeypatch):
        test_settings.max_iterations = 3
        test_settings.auto_approve_risk_level = RiskLevel.NONE
        runner = AsyncMock(return_value={"success": True})
        monkeypatch.setattr(graph, "run_orchestrator_agent", runner)
        await events(api, await submit(api))
        assert runner.await_args.kwargs["workspace_root"] == str(api.project)
        assert runner.await_args.kwargs["max_iterations"] == 3
        assert runner.await_args.kwargs["auto_approve_risk"] == RiskLevel.NONE
        await events(api, await submit(api, max_iterations=2, auto_approve_risk="low"))
        assert runner.await_args.kwargs["max_iterations"] == 2
        assert runner.await_args.kwargs["auto_approve_risk"] == RiskLevel.LOW

    async def test_followup_uses_current_intent(self, api):
        url = await submit(api, "修复文件")
        approval = await pending_request(api, url)
        await api.post(url + "/approve", json={"approval_id": approval["id"], "action": "reject"})
        await events(api, url)
        followup = await submit(api, "这段代码的作用是什么？", followup_of=url.split("/")[-1])
        await events(api, followup)
        detail = (await api.get(followup)).json()
        assert not detail["approvals"]
        assert "修复文件" not in detail["final_summary"]
        assert [x["phase"] for x in detail["phases"] if x["status"] == "skipped"] == [
            "implement", "review",
        ]

    async def test_history_limits_keep_active_tasks(self, api, test_settings):
        test_settings.task_history_limit = 1
        active = await submit(api, "Fix main.py")
        await pending_request(api, active)
        old = await submit(api)
        await events(api, old)
        recent = await submit(api)
        await events(api, recent)
        assert (await api.get(old)).status_code == 404
        assert (await api.get(active)).status_code == 200
        routes._tasks[recent.rsplit("/", 1)[1]]["finished_at"] -= test_settings.task_retention_seconds
        assert (await api.get(recent)).status_code == 404

    async def test_shutdown_cancels_pending_request_and_preserves_draft(self, api, monkeypatch):
        async def run(*, emit, approval_gate, **kwargs):
            emit("tool_call", {
                "tool": "write_patch", "success": True,
                "data": {"file": "calc.new.py", "target_file": "calc.py", "sha256": "abc"},
            })
            await approval_gate.request("run_tests", {}, "reviewer", RiskLevel.MEDIUM)

        monkeypatch.setattr(graph, "run_orchestrator_agent", run)
        url = await submit(api, "Fix calc.py")
        await pending_request(api, url)
        async with asyncio.timeout(2):
            await routes.shutdown_tasks()
        detail = (await api.get(url)).json()
        assert detail["status"] == "failed" and detail["outcome"] == "partial"
        assert detail["approvals"][0]["decision_reason"] == "task cancelled"
        assert detail["verification"] == "unverified"
        assert "calc.new.py" in detail["final_summary"]
        frames = await events(api, url)
        assert [e for e, *_ in frames if e in ("done", "error")] == ["error"]
        assert frames[-2][0] == "summary"
        assert frames[-2][1]["changes"] == detail["final_summary"]
        assert not routes._task_refs

    async def test_compact_history_preserves_report_and_replay(self, api, test_settings, monkeypatch):
        async def run(*, emit, **kwargs):
            emit("tool_call", {
                "tool": "read_file", "success": True,
                "data": {"file": "large.py", "content": "x" * 50000},
            })
            return {"success": True, "final_summary": "read large.py"}

        test_settings.task_history_bytes = 4096
        monkeypatch.setattr(graph, "run_orchestrator_agent", run)
        url = await submit(api)
        task_id = url.split("/")[-1]
        # Fast tasks can finish before the POST response crosses the middleware.
        await events(api, url)
        detail = (await api.get(url)).json()
        assert detail["tool_results"][0]["data"] == {"file": "large.py", "truncated": True}
        assert detail["final_summary"] == "read large.py"
        assert routes._tasks[task_id]["history_bytes"] < test_settings.task_history_bytes
        assert [kind for kind, *_ in await events(api, url)] == ["summary", "done"]
