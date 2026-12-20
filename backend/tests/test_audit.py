"""Tests for audit logging."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import create_engine, select

from app import db
from app.audit import logger as audit
from app.audit.logger import AuditRecord, audit_task_id, get_recent_events, log_event
from app.main import create_app, lifespan


class TestAuditLogger:
    def test_log_tool_call(self):
        event = log_event(
            event_type="tool_call",
            agent="orchestrator",
            tool_name="read_file",
            risk_level="low",
            parameters={"file_path": "test.py"},
            output_summary="3 lines read",
            duration_ms=12.5,
            success=True,
        )
        assert event["event_type"] == "tool_call"
        assert event["tool_name"] == "read_file"
        assert event["success"] == "true"
        assert event["duration_ms"] == 12.5

    def test_log_model_decision(self):
        event = log_event(
            event_type="model_decision",
            agent="planner",
            tool_name=None,
            risk_level=None,
            parameters={"decision": "run_tests"},
            output_summary="Planner decided to run tests",
        )
        assert event["event_type"] == "model_decision"

    def test_recent_events_limit(self):
        for i in range(10):
            log_event(event_type="tool_call", tool_name=f"tool_{i}")
        events = get_recent_events(limit=5)
        assert len(events) == 5

    def test_output_truncation(self):
        long_output = "x" * 1000
        event = log_event(event_type="tool_call", output_summary=long_output)
        assert len(event["output_summary"]) <= 500

    def test_bounded_log_and_large_fields(self, monkeypatch):
        monkeypatch.setattr(audit, "MAX_AUDIT_EVENTS", 2)
        for i in range(3):
            log_event(event_type="tool_call", tool_name=str(i), parameters={"content": "x" * 10000})
        assert [row["tool_name"] for row in get_recent_events()] == ["1", "2"]
        assert get_recent_events()[0]["parameters"]["truncated"]
        assert get_recent_events(0) == []

    @pytest.mark.asyncio
    async def test_concurrent_tasks_keep_distinct_ids(self):
        async def log(task_id):
            token = audit_task_id.set(task_id)
            try:
                await asyncio.sleep(0)
                return log_event(event_type="approval", extra={"approval_id": "a1"})
            finally:
                audit_task_id.reset(token)

        first, second = await asyncio.gather(log("t1"), log("t2"))
        assert first["extra"] == {"task_id": "t1", "approval_id": "a1"}
        assert second["extra"] == {"task_id": "t2", "approval_id": "a1"}
        assert audit_task_id.get() is None

    @pytest.mark.asyncio
    async def test_startup_with_unavailable_database(self, caplog):
        async with lifespan(create_app()):
            assert not db.initialized
            event = log_event(event_type="approval")
        assert "Using memory only" in caplog.text
        assert event in get_recent_events()

    @pytest.mark.asyncio
    async def test_full_queue_retains_event_in_memory(self, monkeypatch, caplog):
        monkeypatch.setattr(db, "initialized", True)
        monkeypatch.setattr(audit, "MAX_PENDING_WRITES", 0)
        event = log_event(event_type="approval")
        assert event in get_recent_events() and not audit._pending_writes
        assert "Audit queue full" in caplog.text and event["event_id"] in caplog.text

    @pytest.mark.asyncio
    async def test_write_failure_is_visible(self, monkeypatch, caplog):
        monkeypatch.setattr(db, "initialized", True)
        event = log_event(event_type="approval")
        await audit.flush_pending_writes()
        assert event in get_recent_events()
        assert event["event_id"] in caplog.text
        assert "memory-only" in caplog.text

    @pytest.mark.asyncio
    async def test_new_database_and_shutdown_flush(self, monkeypatch, tmp_path):
        # Exercise real SQLAlchemy DDL, transactions and restart against a private file.
        url = f"sqlite:///{tmp_path / 'audit.sqlite'}"
        engine = create_engine(url)

        @asynccontextmanager
        async def begin():
            with engine.begin() as connection:
                yield SimpleNamespace(
                    run_sync=AsyncMock(side_effect=lambda fn: fn(connection)),
                    execute=AsyncMock(side_effect=connection.execute),
                )

        local = SimpleNamespace(begin=begin, dispose=AsyncMock(side_effect=engine.dispose))
        monkeypatch.setattr(db, "_engine", local)
        async with lifespan(create_app()):
            assert db.initialized
            event = log_event(event_type="tool_call", tool_name="read_file",
                              parameters={"file_path": "demo.py"}, extra={"task_id": "task-1"})

        local.dispose.assert_awaited_once()
        assert not audit._pending_writes and not db.initialized
        assert db._engine is None and db._sessionmaker is None
        reopened = create_engine(url)
        try:
            with reopened.connect() as connection:
                stored = connection.execute(select(AuditRecord)).mappings().one()
                assert stored["event_id"] == event["event_id"]
                assert stored["extra"]["task_id"] == "task-1"
                assert stored["parameters"] == {"file_path": "demo.py"}
        finally:
            reopened.dispose()
