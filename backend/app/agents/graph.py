"""Task entry points. LangGraph callers adapt to the same goal loop as HTTP."""
from __future__ import annotations

import json
import logging
from typing import Any, Literal

from langgraph.graph import END, StateGraph
from langgraph.graph.state import CompiledStateGraph

from app.agents.execution import execute_tool
from app.config import get_settings
from app.security.approval_gate import AutoApproveGate, EmitFn, _BaseGate
from app.security.permissions import RiskLevel
from app.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)


# ── State Schema ───────────────────────────────────────────

def _initial_state(
    task: str,
    workspace_root: str,
    max_iterations: int = 15,
    messages: list | None = None,
) -> dict[str, Any]:
    return {
        "task": task,
        "workspace_root": workspace_root,
        "messages": messages or [],
        "plan": [],
        "current_step_index": 0,
        "observations": [],
        "tool_results": [],
        "iteration": 0,
        "max_iterations": max_iterations,
        "next_action": "continue",
        "final_summary": "",
        "error": None,
        "approval_required": False,
        "pending_approval_id": None,
    }


# ── Tool Execution Node ────────────────────────────────────

async def tool_executor_node(
    state: dict[str, Any],
    *,
    gate: _BaseGate | None = None,
    threshold: RiskLevel = RiskLevel.LOW,
    emit: EmitFn | None = None,
) -> dict[str, Any]:
    """Execute one step and convert structured results to bounded text observations."""
    plan = state.get("plan", [])
    idx = state.get("current_step_index", 0)
    if idx >= len(plan):
        return state
    if idx:
        # The planner counts the first iteration of each new plan.
        state["iteration"] += 1
    step = plan[idx]
    fields = step if isinstance(step, dict) else vars(step)
    name = fields.get("tool_name")
    if name is None:
        fields["status"] = "completed"
    else:
        registry = ToolRegistry(state["workspace_root"], candidates=state.setdefault("candidates", {}))
        result = await execute_tool(
            registry, name, fields.get("tool_args", {}), agent="单智能体",
            gate=gate or AutoApproveGate(), threshold=threshold, emit=emit,
        )
        state["tool_results"].append({"agent": "单智能体", **result.to_dict()})
        summary = result.error or json.dumps(result.data, ensure_ascii=False, default=str)
        fields.update(status="completed" if result.success else "failed", result_summary=summary[:300])
        state["observations"].append(f"[{name}] success={result.success} | {summary[:300]}")
        if not result.success:
            state["error"] = result.error or f"{name} failed"
    state["current_step_index"] = idx + 1
    return state


# ── Observation Node ───────────────────────────────────────

async def observation_node(state: dict[str, Any]) -> dict[str, Any]:
    """Record observations and prepare for reflection.

    Collected from the last tool execution result.
    """
    logger.info("OBSERVATION | iteration=%d", state.get("iteration", 0))
    # In a full implementation this would parse tool output and extract insights.
    # Currently, tool_executor_node already records observations.
    return state


# ── Routing ────────────────────────────────────────────────

def _router_after_planner(state: dict[str, Any]) -> Literal["tool_executor", "summarizer"]:
    """After planning: if plan has tool steps → execute, else → summarize."""
    plan = state.get("plan", [])
    next_action = state.get("next_action", "continue")

    if next_action == "finish" or len(plan) == 0:
        return "summarizer"

    return "tool_executor" if state.get("current_step_index", 0) < len(plan) else "summarizer"


def _router_after_reflector(state: dict[str, Any]) -> Literal["planner", "tool_executor", "summarizer"]:
    """After reflection: continue, replan, or finish."""
    next_action = state.get("next_action", "finish")
    iteration = state.get("iteration", 0)
    max_iter = state.get("max_iterations", 15)

    if next_action == "finish" or iteration >= max_iter:
        return "summarizer"
    if next_action == "replan":
        return "planner"

    # continue — check if there are more tool steps
    plan = state.get("plan", [])
    idx = state.get("current_step_index", 0)
    if idx < len(plan):
        return "tool_executor"
    return "summarizer"


# ── Build Graph ────────────────────────────────────────────

def build_agent_graph(
    *,
    gate: _BaseGate | None = None,
    threshold: RiskLevel = RiskLevel.LOW,
    emit: EmitFn | None = None,
) -> CompiledStateGraph:
    """Expose the unified runtime through the existing compiled graph interface."""
    async def execute(state: dict[str, Any]):
        result = await run_agent(
            state["task"], state["workspace_root"], max_iterations=state.get("max_iterations"),
            auto_approve_risk=threshold.value, approval_gate=gate, emit=emit,
            context=state.get("context", ""), checks=state.get("checks"),
            resume=state.get("tool_results"),
        )
        return {**state, **result}

    graph = StateGraph(dict)
    graph.add_node("goal_loop", execute)
    graph.set_entry_point("goal_loop")
    graph.add_edge("goal_loop", END)
    return graph.compile()


async def run_agent(task: str, workspace_root: str, max_iterations: int | None = None,
                    **kwargs: Any) -> dict[str, Any]:
    """Single-planner entry point into the shared goal loop."""
    return await run_orchestrator_agent(task, workspace_root, max_iterations=max_iterations,
                                        single=True, **kwargs)


async def run_orchestrator_agent(
    task: str,
    workspace_root: str,
    auto_approve_risk: str | None = None,
    approval_gate: _BaseGate | None = None,
    emit: EmitFn | None = None,
    max_iterations: int | None = None,
    context: str = "",
    read_only: bool = False,
    single: bool = False,
    checks: list[str] | None = None,
    resume: list[dict] | None = None,
) -> dict[str, Any]:
    """Run a task and return its typed evidence and conversational reply."""
    from app.agents.orchestrator import Orchestrator

    orch = Orchestrator(
        workspace_root=workspace_root,
        auto_approve_risk=RiskLevel(auto_approve_risk or get_settings().auto_approve_risk_level),
        approval_gate=approval_gate, emit=emit, max_iterations=max_iterations,
    )
    result = await orch.run(task, context=context, read_only=read_only,
                            single=single, checks=checks, resume=resume)
    return {
        "task": task,
        "goal": result.goal, "plan": result.plan, "next_action": "finish",
        "iteration": result.iterations, "success": result.success,
        "outcome": result.outcome,
        "verification": result.verification,
        "phases": result.phases,
        "analyst_output": result.analyst_result.output if result.analyst_result else "",
        "implementer_output": result.implementer_result.output if result.implementer_result else "",
        "reviewer_output": result.reviewer_result.output if result.reviewer_result else "",
        "approvals": [a.to_dict() for a in result.approvals],
        "tool_results": result.tool_results,
        "final_summary": result.final_summary,
        "error": result.error,
        "duration_ms": result.total_duration_ms,
    }
