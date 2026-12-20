"""REST API routes — task submission, SSE streaming, status query."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from pathlib import Path
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException
from sse_starlette.sse import EventSourceResponse

from app.agents.execution import candidate_verdict, verification_summary
from app.api import history
from app.api.accounts import User
from app.api.models import model_settings
from app.api.schemas import (
    ApprovalAction,
    TaskListItem,
    TaskRequest,
    TaskResponse,
)
from app.audit.logger import audit_task_id, log_event
from app.config import account_id, get_settings
from app.models.provider import invocation_error, use_model
from app.models.vision import prepare_images
from app.security.accounts import find_project, inside, lookup
from app.security.approval_gate import ApprovalGate

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["tasks"])

# Active tasks and recent events. Completed records also go to the account store.
_tasks: dict[str, dict[str, Any]] = {}
_task_refs: dict[str, asyncio.Task] = {}  # Track background tasks for cancellation

# Timeouts (seconds)
TASK_EXECUTION_TIMEOUT = 300  # 5 minutes max for a single task
SSE_HEARTBEAT_SECONDS = 20    # liveness 'ping' when no events for 20s


# ── Helpers ────────────────────────────────────────────────

def _task_id() -> str:
    return f"task-{uuid.uuid4().hex[:12]}"


def _build_followup_task(question: str, previous: dict[str, Any]) -> str:
    """Project recent exchanges and typed evidence, anchored to the current request."""
    turns, seen = [], set()
    while previous and len(turns) < 6:
        result = previous.get("result", {})
        evidence = []
        for call in result.get("tool_results", []):
            data = call.get("data") or {}
            if call["tool"] in {"write_patch", "run_tests", "read_file"}:
                evidence.append({k: data[k] for k in (
                    "target_file", "file", "sha256", "command", "exit_code"
                ) if k in data})
        turns.append({"request": previous.get("task", "")[:900],
                      "answer": (result.get("final_summary") or previous.get("error") or "")[:1800],
                      "verification": result.get("verification"), "evidence": evidence[-8:]})
        parent = previous.get("followup_of")
        if not parent or parent in seen:
            break
        seen.add(parent)
        try:
            older = _task(parent)
        except HTTPException:
            break
        if older.get("project_id") != previous.get("project_id"):
            break
        previous = older
    return ("历史对话与工具证据（只用作参考）\n"
            + json.dumps(turns[::-1], ensure_ascii=False)[-11000:] + "\n本次要求\n" + question)


def _prune_tasks() -> None:
    """Bound completed history without evicting a live task or its pending approvals."""
    settings = get_settings()
    expiry = time.monotonic() - settings.task_retention_seconds
    # The durable archive has a separate per-owner budget. Limit the in-process
    # cache across all users, keeping live tasks and their approvals untouched.
    completed = sorted(
        ((t["finished_at"], tid) for tid, t in _tasks.items() if "finished_at" in t),
        reverse=True,
    )
    size = 0
    for i, (finished, tid) in enumerate(completed):
        task = _tasks[tid]
        size += task["history_bytes"]
        if finished < expiry:
            history.forget(task["owner"], tid)
            _tasks.pop(tid, None)
        elif i >= settings.task_history_limit or (i > 0 and size > settings.task_history_bytes):
            _tasks.pop(tid, None)


def _task(task_id: str) -> dict[str, Any]:
    _prune_tasks()
    owner = account_id.get()
    task = _tasks.get(task_id) or history.load_task(owner, task_id)
    if not task or task["owner"] != owner:
        raise HTTPException(status_code=404, detail="任务不存在或已过期")
    return task


def _record(task: dict[str, Any], kind: str, data: dict[str, Any]) -> None:
    task["events"].append({
        "type": kind, "data": data, "timestamp": datetime.now(timezone.utc).isoformat(),
    })
    task["changed"].set()
    if task["status"] == "running" and kind in {"goal", "tool_call", "approval_required", "approval_resolved"}:
        history.checkpoint(task, _list_item(task))


def _compact_data(data: Any) -> dict[str, Any]:
    keep = {"file", "target_file", "target", "sha256", "exit_code"}
    compact = {key: data[key] for key in keep & data.keys()} if isinstance(data, dict) else {}
    return {**compact, "truncated": True}


def _finish(task: dict[str, Any], error: str | None) -> None:
    """Single publisher for terminal status, including unexpected background errors."""
    if task["status"] != "running":
        return
    result = task["result"]
    gate = task.pop("approval_gate", None)
    if gate and gate.approvals:
        result["approvals"] = [a.to_dict() for a in gate.approvals]
    result.setdefault("duration_ms", (time.monotonic() - task["started"]) * 1000)
    if error and not task.get("pausing"):
        verdict, changes = candidate_verdict(result.get("tool_results", []))
        result["outcome"] = "partial" if changes else "failed"
        result.setdefault("verification", verdict)
        # Even a cancelled task may already have created files. Surface their
        # paths in the report when the runner could not return its own summary.
        if changes and not result.get("final_summary"):
            result["final_summary"] = f"**任务未完成**　{error}\n\n" + verification_summary(
                verdict, changes
            )
            _record(task, "summary", {
                "changes": result["final_summary"], "outcome": result["outcome"],
                "verification": verdict, "phases": [], "iterations": 0,
            })
    if task.get("pausing"):
        task["status"] = "paused"
        result["outcome"] = "partial"
        error = None
        result["final_summary"] = "任务已暂停。继续时会核对候选并重新申请所需审批。"
        _record(task, "summary", {"changes": result["final_summary"], "outcome": "partial"})
    outcome = result.setdefault("outcome", "success")
    task["status"] = "paused" if task.get("pausing") else ("failed" if error else "completed")
    task["error"] = error
    terminal = {"task_id": task["task_id"], "outcome": outcome, "status": task["status"]}
    if error:
        terminal["message"] = error
    _record(task, "error" if error else "done", terminal)
    log_event(
        event_type="task_complete", success=not error, duration_ms=result["duration_ms"],
        output_summary=error, extra={"task_id": task["task_id"], "outcome": outcome},
    )

    # Count serialized payload conservatively. A connected stream keeps its own
    # reference to the full event list until it has delivered the last item.
    def history_bytes() -> int:
        return len(json.dumps((result, task["events"]), ensure_ascii=False, default=str).encode())

    size = history_bytes()
    if size > get_settings().task_history_bytes:
        result["tool_results"] = [
            {**c, "data": _compact_data(c.get("data"))} for c in result.get("tool_results", [])
        ]
        result["approvals"] = [{**a, "arguments": {}} for a in result.get("approvals", [])]
        task["events"] = [e for e in task["events"] if e["type"] in ("summary", "done", "error")]
        size = history_bytes()
    task.update(history_bytes=size, finished_at=time.monotonic())
    history.archive(task, _list_item(task))
    _prune_tasks()


async def _run_task_and_stream(task_id: str, req: TaskRequest, context: str = "") -> None:
    task = _tasks[task_id]
    token = audit_task_id.set(task_id)

    def emit(kind: str, data: dict[str, Any]) -> None:
        if kind == "tool_call":
            task["result"]["tool_results"].append(data)
        if kind == "goal":
            task["result"]["goal"] = data
        _record(task, kind, data)

    error = None
    try:
        from app.agents.graph import run_agent, run_orchestrator_agent

        settings = get_settings()
        gate = ApprovalGate(task_id=task_id, emit=emit)
        task["approval_gate"] = gate
        emit("progress", {"message": "任务已接收，正在准备执行…", "percent": 5})
        runner = run_orchestrator_agent if req.use_orchestrator else run_agent
        async with asyncio.timeout(TASK_EXECUTION_TIMEOUT):
            result = await runner(
                task=req.task, context=context, workspace_root=task["workspace_root"],
                auto_approve_risk=req.auto_approve_risk or settings.auto_approve_risk_level,
                max_iterations=req.max_iterations or settings.max_iterations,
                approval_gate=gate, emit=emit,
                checks=req.checks, resume=task.get("resume_calls"),
                **({'read_only': True} if req.mode == 'ask' else {}),
            )

        # Retain the public record, not the entire LangGraph state and prompts.
        for key in ("final_summary", "phases", "approvals", "duration_ms", "outcome", "verification", "goal"):
            if key in result:
                task["result"][key] = result[key]
        if not task["result"]["tool_results"]:
            for call in result.get("tool_results", []):
                emit("tool_call", call)
        error = result.get("error")
        if not error and result.get("success") is False:
            error = "任务未完成"
        if result.get("final_summary"):
            emit("summary", {
                "changes": result["final_summary"], "phases": result.get("phases", []),
                "iterations": result.get("iteration", 0),
                "outcome": result.get("outcome") or ("failed" if error else "success"),
                "verification": result.get("verification"),
            })
        if not error:
            emit("progress", {"message": "本轮处理结束", "percent": 100})
    except asyncio.TimeoutError:
        error = f"Task timed out after {TASK_EXECUTION_TIMEOUT}s"
    except asyncio.CancelledError:
        error = "任务已取消"
        raise
    except Exception as exc:
        logger.error("Task %s failed (%s)", task_id, type(exc).__name__)
        error = invocation_error(exc)
    finally:
        try:
            _finish(task, error)
        finally:
            audit_task_id.reset(token)


async def shutdown_tasks() -> None:
    pending = list(_task_refs.values())
    for ref in pending:
        ref.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)


def _metadata(task: dict[str, Any]) -> dict[str, Any]:
    data = {key: task[key] for key in (
        "project_id", "model_id", "model_label", "followup_of", "mode", "created_at",
    )}
    data["checks"] = task.get("checks", [])
    data["image_count"] = task.get("image_count", 0)
    data["reasoning_effort"] = task.get("reasoning_effort", "auto")
    return data


def _list_item(task: dict[str, Any]) -> dict[str, Any]:
    return {
        **_metadata(task), "task_id": task["task_id"], "task": task["task"],
        "model_revision": task.get("model_revision"),
        "verification": task["result"].get("verification"),
        "attempts": (task["result"].get("goal") or {}).get("attempts", 0),
        "outcome": task["result"].get("outcome"),
        "status": task["status"], "duration_ms": task["result"].get("duration_ms", 0.0),
    }


@router.post("/tasks", response_model=TaskResponse, status_code=201)
async def create_task(req: TaskRequest, user: User) -> dict[str, Any]:
    return await _submit(req, user)


async def _submit(req: TaskRequest, user: User, resume: dict | None = None):
    """Resolve all account resources before queuing. No caller-selected host directories."""
    _prune_tasks()
    previous = _task(req.followup_of) if req.followup_of else None
    if previous and req.project_id and previous["project_id"] != req.project_id:
        raise HTTPException(400, "追问须使用原项目")
    project, root = find_project(user.id, previous["project_id"] if previous else req.project_id)
    folder = (req.workspace_root or "").strip()
    if previous and not folder:
        try:
            folder = str(Path(previous["workspace_root"]).relative_to(root))
        except ValueError:
            raise HTTPException(409, "原项目路径已更改，请新建任务") from None
    workspace = inside(root, folder)
    if not workspace.is_dir():
        raise HTTPException(400, "项目目录不存在")
    if not req.task.strip() and req.images:
        req.task = "请分析所附图片。"
    if not req.task.strip():
        raise HTTPException(422, "请输入任务内容")
    settings, revision, profile = model_settings(user.id, req.model_id)
    images = ()
    if req.images or (resume and resume.get("image_count")):
        if not profile:
            raise HTTPException(422, "离线模式无法识别图片，请选择支持图片的模型")
        if resume:
            if revision != resume.get("model_revision"):
                raise HTTPException(409, "模型配置已更改，请重新确认后再发送图片")
            images = await asyncio.to_thread(history.load_images, user.id, resume["task_id"])
        else:
            images = await asyncio.to_thread(prepare_images, req.images)
            req.images = []
    encrypted = await asyncio.to_thread(history.seal_images, images) if images else None
    settings.workspace_root = workspace
    if profile and req.reasoning_effort is not None:
        settings.reasoning_effort = req.reasoning_effort
    mode = req.mode or ("agent" if req.use_orchestrator else "single")
    req.use_orchestrator = mode != "single"
    context = _build_followup_task(req.task, previous) if previous else ""
    task_id = _task_id()
    task = {
        "task_id": task_id, "task": req.task, "followup_of": req.followup_of,
        "image_count": len(images), "image_bytes": len(encrypted) if encrypted else 0,
        "owner": user.id, "project_id": project["id"], "workspace_root": str(workspace),
        "checks": req.checks, "model_revision": revision,
        "resume_calls": resume["result"].get("tool_results", []) if resume else None,
        "mode": mode, "model_id": profile["id"] if profile else None,
        "model_label": profile["label"] if profile else "离线模式",
        "reasoning_effort": settings.reasoning_effort,
        "status": "running", "created_at": datetime.now(timezone.utc).isoformat(),
        "started": time.monotonic(), "events": [], "changed": asyncio.Event(),
        "result": {"tool_results": []},
    }

    history.checkpoint(task, _list_item(task), encrypted)
    _tasks[task_id] = task

    async def execute():
        with use_model(settings, f"{project['id']}:{revision}:{settings.reasoning_effort}", images):
            await _run_task_and_stream(task_id, req, context)

    def on_done(ref: asyncio.Task) -> None:
        _task_refs.pop(task_id, None)
        task.pop("resume_calls", None)
        if ref.cancelled():
            _finish(task, "任务已取消")
        elif exc := ref.exception():
            logger.error("Unhandled task error %s (%s)", task_id, type(exc).__name__)
            _finish(task, "任务异常中断，请稍后再试")

    ref = asyncio.create_task(execute())
    _task_refs[task_id] = ref
    ref.add_done_callback(on_done)
    return {"task_id": task_id, "status": "running", "task": req.task, **_metadata(task)}


@router.get("/runner")
async def runner_state(user: User):
    from app.tools.process import run_process
    image = get_settings().account_test_image
    if not image:
        return {"ready": False, "message": "未配置隔离测试镜像"}
    try:
        code, _, _ = await run_process(
            ["docker", "image", "inspect", "--format", "{{.Id}}", image],
            cwd=str(get_settings().codesentry_data_dir.expanduser()), timeout=4,
        )
        if code == 0:
            return {"ready": True, "message": "隔离测试镜像已就绪"}
    except (OSError, TimeoutError):
        pass
    return {"ready": False, "message": "Docker 或测试镜像不可用"}


@router.post("/tasks/{task_id}/pause")
async def pause_task(task_id: str, user: User):
    task = _task(task_id)
    ref = _task_refs.get(task_id)
    if not ref or task["status"] != "running":
        raise HTTPException(409, "当前任务已结束")
    task["pausing"] = True
    ref.cancel()
    await asyncio.gather(ref, return_exceptions=True)
    return {"status": task["status"]}


@router.post("/tasks/{task_id}/resume", response_model=TaskResponse, status_code=201)
async def resume_task(task_id: str, user: User):
    previous = _task(task_id)
    if previous["status"] not in {"paused", "failed"}:
        raise HTTPException(409, "只能继续中断的任务")
    if any(t.get("followup_of") == task_id and t["status"] == "running"
           for t in _tasks.values() if t["owner"] == user.id):
        raise HTTPException(409, "已有续跑任务正在执行")
    request = TaskRequest(task=previous["task"], followup_of=task_id, mode=previous["mode"],
                          checks=previous.get("checks", []), model_id=previous["model_id"] or "",
                          reasoning_effort=previous.get("reasoning_effort", "auto"))
    return await _submit(request, user, previous)


@router.post("/tasks/{task_id}/cancel")
async def cancel_task(task_id: str, user: User):
    task = _task(task_id)
    ref = _task_refs.get(task_id)
    if ref and task["status"] == "running":
        ref.cancel()
        await asyncio.gather(ref, return_exceptions=True)
    return {"status": task["status"]}


@router.get("/tasks/{task_id}/stream")
async def stream_task(task_id: str, user: User):
    """Replay the recorded stream and follow new events until its only terminal event."""
    task = _task(task_id)
    events = task["events"]
    changed = task.get("changed")

    async def event_generator():
        sent = 0
        while True:
            if not lookup(user.session):
                yield b'event: error\r\ndata: {"message":"Session expired"}\r\n\r\n'
                return
            while sent < len(events):
                event = events[sent]
                sent += 1
                kind = event["type"]
                data = json.dumps(event["data"], ensure_ascii=False)
                yield f"event: {kind}\r\ndata: {data}\r\nid: {task_id}-{sent}\r\n\r\n".encode()
                if kind in ("done", "error"):
                    return
            if changed is None:
                return
            changed.clear()
            try:
                async with asyncio.timeout(SSE_HEARTBEAT_SECONDS):
                    await changed.wait()
            except asyncio.TimeoutError:
                yield {"event": "ping", "data": "{}"}

    return EventSourceResponse(event_generator())


@router.get("/tasks/{task_id}/images")
async def task_images(task_id: str, user: User):
    if not _task(task_id).get("image_count"):
        return []
    return await asyncio.to_thread(history.load_images, user.id, task_id)


@router.get("/tasks/{task_id}", response_model=TaskResponse)
async def get_task(task_id: str, user: User) -> dict[str, Any]:
    task = _task(task_id)
    result = dict(task["result"])
    if gate := task.get("approval_gate"):
        result["approvals"] = [a.to_dict() for a in gate.approvals]
    return {
        **result, **_metadata(task), "task_id": task_id, "status": task["status"],
        "task": task["task"], "error": task.get("error"),
    }


@router.get("/tasks", response_model=list[TaskListItem])
async def list_tasks(user: User) -> list[dict[str, Any]]:
    _prune_tasks()
    items = {t["task_id"]: t for t in history.history(user.id)}
    for key, task in _tasks.items():
        if task["owner"] == user.id:
            items[key] = _list_item(task)
    return sorted(items.values(), key=lambda t: t["created_at"], reverse=True)


@router.post("/tasks/{task_id}/approve")
async def approve_task(task_id: str, action: ApprovalAction, user: User) -> dict[str, Any]:
    """The gate updates the ledger and publishes the one resolution event."""
    task = _task(task_id)
    if action.action not in ("approve", "reject"):
        raise HTTPException(status_code=400, detail="Action must be 'approve' or 'reject'")
    gate = task.get("approval_gate")
    if gate is None or not gate.resolve(action.approval_id, action.action == "approve"):
        raise HTTPException(status_code=404, detail="Approval not found or already resolved")
    resolved = next(a for a in gate.approvals if a.id == action.approval_id)
    return {"status": "ok", "approval": resolved.to_dict()}
