"""Base class for sub-agents — every sub-agent has a restricted tool set and role.

Sub-agents call the LLM via _llm_call(), which handles the tool-calling loop:
  LLM → tool_calls → execute tools → ToolMessage → LLM → ... → final text
"""

from __future__ import annotations

import asyncio
from pathlib import Path
import json
import logging
import time
from dataclasses import dataclass, field
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage

from app.agents.execution import execute_tool
from app.config import get_settings
from app.memory.compressor import compress_if_needed
from app.models.options import text_content
from app.models.provider import ModelNotConfigured, invocation_error
from app.models.vision import with_images
from app.security.approval_gate import AutoApproveGate, EmitFn, _BaseGate
from app.security.permissions import RiskLevel, needs_approval
from app.tools.base import ToolResult
from app.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)


@dataclass
class SubAgentResult:
    """Structured result from a sub-agent invocation."""

    agent_name: str
    success: bool
    output: str
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None
    duration_ms: float = 0.0
    degraded: bool = False


@dataclass
class ModelBudget:
    """One shared count for every model round, including retries and wrap-ups."""
    remaining: int
    reserve: int = 0

    def consume(self) -> None:
        if self.remaining <= self.reserve:
            raise RuntimeError("已达到任务的模型调用轮数上限")
        self.remaining -= 1


class BaseSubAgent:
    """Abstract base for sub-agents.

    Each sub-agent:
      - Has a name and role description (system prompt)
      - Gets a restricted list of tool NAMES that it may call
      - Reports results back to the Orchestrator
      - Cannot directly execute HIGH-risk tools without Orchestrator approval
    """

    name: str = "base"
    description: str = ""
    allowed_tools: list[str] = []
    max_rounds = 6

    def __init__(
        self,
        workspace_root: str,
        auto_approve_risk: RiskLevel = RiskLevel.LOW,
        approval_gate: _BaseGate | None = None,
        emit: EmitFn | None = None,
        *,
        candidates: dict[str, str] | None = None,
        budget: ModelBudget | None = None,
    ):
        self.workspace_root = workspace_root
        self._registry = ToolRegistry(workspace_root, candidates=candidates)
        self.auto_approve_risk = auto_approve_risk
        self.approval_gate = approval_gate or AutoApproveGate()
        self._emit = emit
        self.budget = budget
        self._records: list[dict[str, Any]] = []

    def _emit_event(self, event_type: str, data: dict[str, Any]) -> None:
        """Push a live event to the SSE stream if a sink is wired in."""
        if self._emit is None:
            return
        try:
            self._emit(event_type, data)
        except Exception:  # never let SSE plumbing break the agent
            logger.debug("%s | emit failed", self.name)

    @property
    def tools(self) -> list[Any]:
        """Return the tool instances this agent is allowed to use."""
        return [
            self._registry.get(name)
            for name in self.allowed_tools
            if name in self._registry
        ]

    @property
    def system_prompt(self) -> str:
        """Return the system prompt for this agent. Override in subclasses."""
        return (
            f"You are {self.name}, a sub-agent of CodeSentry. "
            f"{self.description}\n\n"
            f"You may only use the following tools: {', '.join(self.allowed_tools)}. "
            f"Do not attempt to use other tools. "
            f"Report your findings clearly and concisely."
        )

    # ── LLM tool-calling loop ────────────────────────────────

    async def _tool(self, name: str, **kwargs: Any) -> ToolResult:
        if name not in self.allowed_tools:
            raise ValueError(f"{self.name} cannot use tool {name}")
        result = await execute_tool(
            self._registry, name, kwargs, agent=self.name, gate=self.approval_gate,
            threshold=self.auto_approve_risk, emit=self._emit,
        )
        self._records.append({"agent": self.name, **result.to_dict()})
        return result

    async def _llm_call(self, task: str) -> str:
        """Record each tool at execution time so later errors cannot discard work."""
        from app.models.provider import get_model

        model = get_model()
        budget = self.budget or ModelBudget(get_settings().max_iterations)
        conversation = [SystemMessage(content=self.system_prompt), HumanMessage(content=task)]
        bound = model.bind_tools([tool.to_openai_function() for tool in self.tools])

        async def invoke(client):
            nonlocal conversation
            conversation = await compress_if_needed(conversation, model=None)
            for attempt in range(2):
                budget.consume()
                try:
                    async with asyncio.timeout(90):
                        return await client.ainvoke(with_images(conversation))
                except asyncio.TimeoutError as exc:
                    if attempt or budget.remaining == 0:
                        raise TimeoutError("模型调用超时（90 秒）") from exc
                    logger.warning("%s | model timeout, retrying", self.name)

        for round_num in range(self.max_rounds):
            self._emit_event("progress", {
                "message": f"{self.name} 正在处理第 {round_num + 1} 轮，剩余 {budget.remaining} 次模型调用",
            })
            if budget.remaining <= budget.reserve:
                if self._records:
                    return ""
                budget.consume()
            response = await invoke(bound)
            tool_calls = getattr(response, "tool_calls", None)
            if not tool_calls:
                return self._extract_text(response)
            conversation.append(response)
            async def dispatch(tc):
                name = tc["name"]
                if name not in self.allowed_tools:
                    return {"success": False, "error": f"Tool {name} unavailable"}
                args = tc["args"]
                if name == "write_patch" and args.get("old_text") is None:
                    candidate = self._registry.candidates.get(args.get("file_path"))
                    if candidate and (Path(self.workspace_root) / candidate).read_bytes() == str(
                        args.get("content", "")
                    ).encode():
                        return {"success": False, "error": "候选内容无变化，请勿重复写入"}
                return (await self._tool(name, **args)).to_dict()

            # Parallelize independent read requests only. Writes, approvals and tests
            # remain ordered, and a denial cancels all remaining actions in this turn.
            if len(tool_calls) > 24:
                raise ValueError("单轮工具请求过多，请缩小任务范围")
            concurrent = all(tc["name"] in {"list_files", "search_code", "git_diff", "read_file"}
                             and not needs_approval(tc["name"], self.auto_approve_risk)
                             for tc in tool_calls)
            values = []
            if concurrent:
                for i in range(0, len(tool_calls), 4):
                    values.extend(await asyncio.gather(*(dispatch(t) for t in tool_calls[i:i + 4])))
            else:
                for tc in tool_calls:
                    value = await dispatch(tc)
                    values.append(value)
                    if (value.get("error") or "").startswith("Approval denied"):
                        return ""
                    if tc["name"] == "run_tests" and (value.get("data") or {}).get("blocked"):
                        return ""
            for tc, feedback in zip(tool_calls, values):
                conversation.append(ToolMessage(
                    content=json.dumps(feedback, ensure_ascii=False, default=str),
                    tool_call_id=tc["id"],
                ))
            conversation.append(HumanMessage(content=(
                "请根据工具的实际结果判断是否需要继续调用工具。"
                "如果信息已经足够，请直接输出最终结论。"
            )))

        if budget.remaining <= budget.reserve:
            return ""
        conversation.append(HumanMessage(content="请根据已执行的工具结果给出文字结论。"))
        return self._extract_text(await invoke(model))

    @staticmethod
    def _extract_text(response: Any) -> str:
        """Extract text content from an LLM response, strip XML tool-call artifacts."""
        import re
        content = response.content if hasattr(response, "content") else str(response)
        text = text_content(content)
        # Strip <invoke>...</invoke> and <parameter>...</parameter> XML blocks
        text = re.sub(r'<invoke[^>]*>.*?</invoke>', '', text, flags=re.DOTALL)
        text = re.sub(r'<parameter[^>]*>.*?</parameter>', '', text, flags=re.DOTALL)
        text = re.sub(r'</invoke>', '', text)
        return text.strip()

    # ── Main entry point ─────────────────────────────────────

    async def run(self, task_context: str) -> SubAgentResult:
        """Only deliberately unconfigured models use the deterministic workflow."""
        started = time.perf_counter()
        self._records = []
        degraded = False
        error = None
        try:
            try:
                output = await self._llm_call(task_context)
            except ModelNotConfigured:
                degraded = True
                output = await self._rule_based_run(task_context)
        except Exception as exc:
            logger.warning("%s interrupted (%s)", self.name, type(exc).__name__)
            error = invocation_error(exc)
            output = f"[{self.name}] 执行中断，已保留 {len(self._records)} 条工具记录。{error}"

        for record in self._records:
            if record["success"]:
                continue
            reason = record.get("error") or ""
            if (record["tool"] == "write_patch" or reason.startswith("Approval denied")
                    or (degraded and record["tool"] == "list_files")):
                error = error or reason or f"{record['tool']} failed"
        return SubAgentResult(
            agent_name=self.name, success=error is None, output=output,
            tool_calls=self._records, error=error, degraded=degraded,
            duration_ms=(time.perf_counter() - started) * 1000,
        )

    async def _rule_based_run(self, task_context: str) -> str:
        return self._fallback_run(task_context)

    def _fallback_run(self, task_context: str) -> str:
        """Deterministic fallback — used if LLM is unavailable.

        Override in subclasses for richer behavior.
        """
        return (
            f"[{self.name}] Would analyze task: {task_context[:200]}\n"
            f"Allowed tools: {', '.join(self.allowed_tools)}\n"
            f"Workspace: {self.workspace_root}"
        )
