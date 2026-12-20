"""Owner-scoped checkpoints and replay. No model clients, prompts or credentials."""

import json
import logging
import sqlite3
import time

from cryptography.fernet import InvalidToken
from fastapi import HTTPException

from app.config import get_settings
from app.security.accounts import database, vault

logger = logging.getLogger(__name__)


def seal_images(images: tuple[str, ...]) -> bytes:
    return vault().encrypt(json.dumps(images).encode())


def load_images(owner: str, task_id: str) -> tuple[str, ...]:
    with database() as conn:
        row = conn.execute("SELECT encrypted FROM task_images WHERE owner=? AND id=?",
                           (owner, task_id)).fetchone()
    if not row:
        raise HTTPException(404, "图片不存在或已过期")
    try:
        return tuple(json.loads(vault().decrypt(row["encrypted"])))
    except (ValueError, InvalidToken):
        raise HTTPException(409, "图片无法读取，请重新粘贴") from None


def _prune_images(conn):
    # Attachments live separately so checkpoints and listings never copy the image bytes.
    conn.execute("""
        DELETE FROM task_images AS i
        WHERE NOT EXISTS (SELECT 1 FROM task_history WHERE owner=i.owner AND id=i.id)
          AND NOT EXISTS (SELECT 1 FROM task_checkpoints WHERE owner=i.owner AND id=i.id)
    """)


def archive(task: dict, metadata: dict) -> None:
    owner = task["owner"]
    payload = json.dumps(
        {k: task[k] for k in ("result", "events", "error", "workspace_root")},
        ensure_ascii=False, default=str,
    )
    head = json.dumps(metadata, ensure_ascii=False)
    size = len(head.encode()) + len(payload.encode()) + task.get("image_bytes", 0)
    settings = get_settings()
    try:
        with database() as conn:
            now = time.time()
            conn.execute("DELETE FROM task_checkpoints WHERE owner=? AND id=?", (owner, task["task_id"]))
            conn.execute("DELETE FROM task_history WHERE finished<?", (now - settings.task_retention_seconds,))
            conn.execute(
                "INSERT INTO task_history VALUES (?,?,?,?,?,?)",
                (owner, task["task_id"], now, head, payload, size),
            )
            records = conn.execute(
                "SELECT id, bytes FROM task_history WHERE owner=? ORDER BY finished DESC", (owner,)
            ).fetchall()
            total = 0
            for index, row in enumerate(records):
                total += row["bytes"]
                if index >= settings.task_history_limit or (index and total > settings.task_history_bytes):
                    conn.execute("DELETE FROM task_history WHERE owner=? AND id=?", (owner, row["id"]))
            _prune_images(conn)
    except sqlite3.Error:
        logger.warning("Task %s retained only in memory", task["task_id"])


def forget(owner: str, task_id: str) -> None:
    with database() as conn:
        conn.execute("DELETE FROM task_history WHERE owner=? AND id=?", (owner, task_id))
        conn.execute("DELETE FROM task_images WHERE owner=? AND id=?", (owner, task_id))


def history(owner: str) -> list[dict]:
    cutoff = time.time() - get_settings().task_retention_seconds
    with database() as conn:
        rows = conn.execute(
            "SELECT metadata FROM task_history WHERE owner=? AND finished>=? ORDER BY finished DESC",
            (owner, cutoff),
        )
        saved = [json.loads(row[0]) for row in rows]
        interrupted = conn.execute(
            "SELECT metadata FROM task_checkpoints WHERE owner=? AND updated>=?", (owner, cutoff),
        ).fetchall()
    return saved + [json.loads(row[0]) for row in interrupted]


def load_task(owner: str, task_id: str) -> dict | None:
    cutoff = time.time() - get_settings().task_retention_seconds
    with database() as conn:
        row = conn.execute(
            "SELECT metadata, payload FROM task_history WHERE owner=? AND id=? AND finished>=?",
            (owner, task_id, cutoff),
        ).fetchone()
        if not row:
            row = conn.execute(
                "SELECT metadata, payload FROM task_checkpoints WHERE owner=? AND id=? AND updated>=?",
                (owner, task_id, cutoff),
            ).fetchone()
    if row:
        return {**json.loads(row["metadata"]), **json.loads(row["payload"]), "owner": owner}
    return None


def checkpoint(task: dict, metadata: dict, images: bytes | None = None) -> None:
    """Persist a bounded recovery view at real boundaries, never a replayable approval."""
    settings = get_settings()
    calls = []
    for action in task["result"]["tool_results"]:
        data = action.get("data") or {}
        keep = {k: data[k] for k in ("file", "target", "target_file", "sha256", "command",
                                    "exit_code", "blocked") if k in data}
        for key in ("stdout", "stderr"):
            if data.get(key):
                keep[key] = data[key][-1500:]
        if action["tool"] in {"write_patch", "run_tests", "read_file"}:
            calls.append({**action, "data": keep})
    goal = task["result"].get("goal", {})
    msg = "任务中断，可从已保存的步骤继续"
    result = {"goal": goal, "outcome": "partial", "tool_results": calls,
              "final_summary": msg, "verification": "unverified" if any(
                  c["tool"] == "write_patch" and c["success"] for c in calls) else "not_applicable"}
    events = [{"type": "tool_call", "data": row} for row in calls]
    if goal:
        events.append({"type": "goal", "data": goal})
    events.extend([{"type": "summary", "data": {"changes": msg, "outcome": "partial"}},
                   {"type": "done", "data": {"outcome": "partial", "status": "paused"}}])
    payload = json.dumps({"workspace_root": task["workspace_root"], "result": result,
                          "error": None, "events": events}, ensure_ascii=False)
    owner = task["owner"]
    now = time.time()
    try:
        with database() as conn:
            expired = conn.execute("DELETE FROM task_checkpoints WHERE updated<?", (now - settings.task_retention_seconds,))
            if images:
                conn.execute("INSERT INTO task_images VALUES (?,?,?)", (owner, task["task_id"], images))
            conn.execute("INSERT OR REPLACE INTO task_checkpoints VALUES (?,?,?,?,?)", (
                owner, task["task_id"], now,
                json.dumps({**metadata, "status": "paused"}, ensure_ascii=False), payload,
            ))
            evicted = conn.execute(
                "DELETE FROM task_checkpoints WHERE owner=? AND id IN "
                "(SELECT id FROM task_checkpoints WHERE owner=? ORDER BY updated DESC LIMIT -1 OFFSET ?)",
                (owner, owner, settings.task_history_limit),
            )
            if expired.rowcount or evicted.rowcount:
                _prune_images(conn)
    except sqlite3.Error:
        if images:
            raise HTTPException(503, "无法保存图片，请稍后重试") from None
        logger.warning("Could not checkpoint running task", exc_info=True)
