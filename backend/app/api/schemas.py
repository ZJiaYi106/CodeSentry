"""Pydantic models for API requests and responses."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import AliasChoices, BaseModel, Field, computed_field, field_validator

from app.config import ReasoningEffort
from app.models.vision import MAX_IMAGES
from app.security.permissions import RiskLevel


# ── Request ────────────────────────────────────────────────

class TaskRequest(BaseModel):
    """Request to start a new coding task."""

    checks: list[str] = Field(default_factory=list, max_length=6)

    @field_validator("checks")
    @classmethod
    def validate_checks(cls, commands: list[str]) -> list[str]:
        from app.agents.goals import command_key
        for command in commands:
            if len(command) > 300:
                raise ValueError("单条验收命令不能超过 300 个字符")
            command_key(command)
        return [command.strip() for command in commands]

    task: str = Field(..., description="The user's coding task description", max_length=10000)
    images: list[str] = Field(default_factory=list, max_length=MAX_IMAGES, repr=False, exclude=True)
    project_id: str | None = None
    workspace_root: str | None = Field(default=None, description="Relative directory in this project")
    model_id: str | None = Field(default=None, description="Omit for account default, empty for offline")
    reasoning_effort: ReasoningEffort | None = None
    mode: Literal["agent", "ask", "single"] | None = None
    auto_approve_risk: RiskLevel | None = None
    max_iterations: int | None = Field(default=None, ge=1, le=100)
    use_orchestrator: bool = Field(default=True, description="Use multi-agent orchestrator instead of single agent")
    followup_of: str | None = Field(
        default=None,
        description="Task ID of a previous task this question follows up on. Recent answers and tool evidence provide context.",
    )


class ApprovalAction(BaseModel):
    """User action on an approval request."""

    approval_id: str = Field(..., description="The approval request ID")
    action: str = Field(..., description="'approve' or 'reject'")


# ── Response ───────────────────────────────────────────────

class PlanStepResponse(BaseModel):
    id: str
    description: str
    tool_name: str | None = None
    tool_args: dict[str, Any] = Field(default_factory=dict)
    status: str = "pending"
    result_summary: str = ""


class ToolCallResponse(BaseModel):
    tool: str
    agent: str | None = None
    success: bool
    data: Any = None
    error: str | None = None
    duration_ms: float = 0.0
    risk_level: str = "low"


class ApprovalResponse(BaseModel):
    id: str
    tool_name: str = Field(validation_alias=AliasChoices("tool_name", "tool"))
    arguments: dict[str, Any] = Field(default_factory=dict)
    risk_level: str = Field(validation_alias=AliasChoices("risk_level", "risk"))
    reason: str
    status: str = "pending"
    decision_reason: str | None = None

    @computed_field
    @property
    def tool(self) -> str:
        return self.tool_name

    @computed_field
    @property
    def risk(self) -> str:
        return self.risk_level


class TimelineEvent(BaseModel):
    type: str  # plan | tool_call | observation | reflection | approval | summary | error | done
    data: dict[str, Any] = Field(default_factory=dict)
    timestamp: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class TaskResponse(BaseModel):
    """Response after task completion or status check."""

    task_id: str
    image_count: int = 0
    project_id: str | None = None
    model_id: str | None = None
    model_label: str | None = None
    reasoning_effort: ReasoningEffort = "auto"
    followup_of: str | None = None
    mode: str = "agent"
    created_at: str | None = None
    status: str  # running | completed | failed | paused
    outcome: str | None = None
    verification: str | None = None
    goal: dict[str, Any] | None = None
    checks: list[str] = Field(default_factory=list)
    task: str
    phases: list[dict[str, Any]] = Field(default_factory=list)
    final_summary: str = ""
    error: str | None = None
    duration_ms: float = 0.0
    approvals: list[ApprovalResponse] = Field(default_factory=list)
    tool_results: list[ToolCallResponse] = Field(default_factory=list)


class TaskListItem(BaseModel):
    """Summary item for task listing."""

    task_id: str
    image_count: int = 0
    project_id: str
    checks: list[str] = Field(default_factory=list)
    model_revision: str | None = None
    outcome: str | None = None
    verification: str | None = None
    attempts: int = 0
    model_id: str | None
    model_label: str
    reasoning_effort: ReasoningEffort = "auto"
    mode: Literal["agent", "ask", "single"]
    followup_of: str | None
    task: str
    status: str
    created_at: str
    duration_ms: float = 0.0


class HealthResponse(BaseModel):
    status: str
    version: str
    provider: str = ""
    model: str = ""
