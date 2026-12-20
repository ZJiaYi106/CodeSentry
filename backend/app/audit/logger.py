"""Audit log models and writer.

Records every model decision, tool call, parameter, output summary, duration,
and risk level for traceability and debugging.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from contextvars import ContextVar
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import JSON, Column, DateTime, Float, Integer, String, Text, insert
from sqlalchemy.dialects.postgresql import JSONB

from app import db
from app.config import account_id

logger = logging.getLogger("codesentry.audit")
audit_task_id: ContextVar[str | None] = ContextVar("audit_task_id", default=None)
MAX_AUDIT_EVENTS = 1000
MAX_PENDING_WRITES = 128
_pending_writes: set[asyncio.Task[None]] = set()


# ── SQLAlchemy Model ──────────────────────────────────────

class AuditRecord(db.Base):
    """Persistent audit log entry."""

    __tablename__ = "audit_records"

    id = Column(Integer, primary_key=True, autoincrement=True)
    event_id = Column(String(36), unique=True, nullable=False, default=lambda: str(uuid.uuid4()))
    timestamp = Column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    event_type = Column(String(64), nullable=False)  # tool_call | model_decision | approval | error
    agent = Column(String(64), nullable=True)
    tool_name = Column(String(64), nullable=True)
    risk_level = Column(String(16), nullable=True)
    parameters = Column(JSON().with_variant(JSONB(), "postgresql"), nullable=True)
    output_summary = Column(Text, nullable=True)
    duration_ms = Column(Float, nullable=True)
    success = Column(String(8), nullable=True)  # "true" / "false"
    extra = Column(JSON().with_variant(JSONB(), "postgresql"), nullable=True)

    def __repr__(self) -> str:
        return f"<AuditRecord {self.event_id} {self.event_type} {self.tool_name}>"


# ── DB persistence ────────────────────────────────────────

async def _persist_to_db(event: dict[str, Any]) -> None:
    """Persist the event with the original timestamp, retaining memory on failure."""
    try:
        engine = await db.get_engine()
        async with engine.begin() as conn:
            row = {**event, "timestamp": datetime.fromisoformat(event["timestamp"])}
            await conn.execute(insert(AuditRecord).values(**row))
        logger.debug("AUDIT DB | persisted event %s", event["event_id"])
    except Exception as exc:
        logger.warning("Audit event %s is memory-only (%s)", event["event_id"], type(exc).__name__)


async def flush_pending_writes() -> None:
    """Drain writes after task shutdown and before closing the database."""
    if _pending_writes:
        try:
            async with asyncio.timeout(10):
                await asyncio.gather(*tuple(_pending_writes), return_exceptions=True)
        except TimeoutError:
            logger.warning("Audit shutdown timed out. Some events may be memory-only.")


# ── In-memory fallback for when DB is not available ───────

_in_memory_log: list[dict[str, Any]] = []


def _bounded_fields(fields: dict[str, Any] | None) -> dict[str, Any] | None:
    """Keep large file bodies and tool outputs out of the audit buffer."""
    if not fields:
        return fields
    data = json.dumps(fields, ensure_ascii=False, default=str)
    if len(data) > 8192:
        return {"truncated": True, "length": len(data)}
    return json.loads(data)


def log_event(
    *,
    event_type: str,
    agent: str | None = None,
    tool_name: str | None = None,
    risk_level: str | None = None,
    parameters: dict[str, Any] | None = None,
    output_summary: str | None = None,
    duration_ms: float | None = None,
    success: bool | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Record an audit event.  Persists to DB when available, falls back to in-memory.

    Returns the event dict.
    """
    extra = _bounded_fields(extra)
    task_id = audit_task_id.get()
    if task_id is not None:
        extra = {**(extra or {}), "task_id": task_id}
    if account_id.get():
        extra = {**(extra or {}), "account_id": account_id.get()}
    event = {
        "event_id": str(uuid.uuid4()),
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "event_type": event_type,
        "agent": agent,
        "tool_name": tool_name,
        "risk_level": risk_level,
        "parameters": _bounded_fields(parameters),
        "output_summary": (output_summary[:500] if output_summary else None),
        "duration_ms": duration_ms,
        "success": "true" if success is True else ("false" if success is False else None),
        "extra": extra,
    }
    _in_memory_log.append(event)
    del _in_memory_log[:-MAX_AUDIT_EVENTS]

    if db.initialized:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            logger.warning("No running event loop. Audit event %s is memory-only", event["event_id"])
        else:
            if len(_pending_writes) < MAX_PENDING_WRITES:
                write = loop.create_task(_persist_to_db(event))
                _pending_writes.add(write)
                write.add_done_callback(_pending_writes.discard)
            else:
                logger.warning("Audit queue full. Event %s is memory-only", event["event_id"])

    logger.info(
        "AUDIT | %s | tool=%s risk=%s success=%s duration=%.1fms",
        event_type,
        tool_name,
        risk_level,
        success,
        duration_ms or 0,
    )
    return event


def get_recent_events(limit: int = 50) -> list[dict[str, Any]]:
    """Return the most recent audit events from the in-memory log."""
    owner = account_id.get()
    events = [e for e in _in_memory_log if (e["extra"] or {}).get("account_id", "") == owner]
    return events[-limit:] if limit > 0 else []
