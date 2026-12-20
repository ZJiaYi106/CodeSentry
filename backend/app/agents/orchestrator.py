"""One resumable goal loop, with a team or a single planner as the action producer."""
from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

from app.agents.base_agent import BaseSubAgent, ModelBudget, SubAgentResult
from app.agents.execution import candidate_verdict, execute_tool, verification_summary
from app.agents.goals import Goal, handoff, latest_runs
from app.agents.implementer import Implementer
from app.agents.repo_analyst import RepoAnalyst
from app.agents.reviewer import Reviewer
from app.audit.logger import log_event
from app.config import account_id, get_settings
from app.models.provider import invocation_error
from app.security.approval_gate import AutoApproveGate, EmitFn, _BaseGate
from app.security.permissions import (
    ApprovalRequest,
    RiskLevel,
    is_tool_allowed,
)

from app.tools.candidates import file_hash
from app.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)


class OrchestratorPhase(str, Enum):
    ANALYZE = "analyze"
    IMPLEMENT = "implement"
    REVIEW = "review"
    DONE = "done"


class TaskIntent(str, Enum):
    """Task intent classified before running the pipeline."""

    ANALYSIS = "analysis"        # read-only: only the analyst runs
    MODIFICATION = "modification"  # full pipeline: analyze + implement + review
    UNKNOWN = "unknown"          # default to read-only on ambiguity


# Keywords marking a read-only analysis / Q&A task. Kept conservative —
# ambiguous words like "检查" (check) are deliberately absent.
_ANALYSIS_KEYWORDS = (
    "分析", "解释", "说明", "讲解", "查看", "看看", "了解", "理解",
    "什么", "哪些", "有没有", "为什么", "怎么样", "如何", "评估", "总结", "报告",
    "审查", "审计", "介绍", "梳理", "解读", "讲解", "架构", "原理", "作用", "干嘛",
    "analyze", "explain", "describe", "what is", "what does", "why",
    "how does", "how do", "review", "evaluate", "summarize",
    "understand", "inspect", "overview", "architecture",
)

_MODIFICATION_KEYWORDS = (
    "修复", "修改", "添加", "新增", "增加", "删除", "移除", "重构",
    "实现", "编写", "创建", "优化", "改进", "升级", "重命名", "迁移",
    "改一", "改成", "改下", "改掉", "加上", "补上", "生成",
    "fix", "add", "remove", "delete", "refactor", "implement", "create",
    "write", "modify", "update", "change", "optimize", "improve",
    "rename", "generate", "patch", "migrate",
)


def classify_task_intent(task: str) -> TaskIntent:
    """Classify a user task as read-only analysis vs code modification.

    Modification keywords win over analysis keywords (e.g. "分析并修复 bug"
    must run the full pipeline). Falls back to UNKNOWN when nothing matches.
    """
    text = task.lower()
    if re.search(r"(只读|仅(?:做)?(?:分析|解释|查看|审查)|只(?:解释|分析|查看|审查)|"
                 r"(?:不要|禁止|别|不用|无需|不允许|不做|请勿).{0,5}(?:改|写|修复|动文件|实现)|"
                 r"read[- ]only|(?:do not|don't|never|without|no) (?:\w+ )?(?:edit|chang|modif|writ|fix)|"
                 r"^(?:请)?(?:怎么|如何|怎样|为什么)|^(?:how (?:can|do|to)|why)\b)", text):
        return TaskIntent.ANALYSIS

    def contains(keywords):
        return any((re.search(r"\b" + k + r"\b", text) if k.isascii() else k in text)
                   for k in keywords)

    if contains(_MODIFICATION_KEYWORDS) or re.search(r"(帮我写|做一个|加个|加一个|重做|改为|重塑|补充|新建|修一下|调整|搭建|开发|[修更]改|\bbuild\b)", text):
        return TaskIntent.MODIFICATION
    if contains(_ANALYSIS_KEYWORDS):
        return TaskIntent.ANALYSIS
    return TaskIntent.UNKNOWN


@dataclass
class OrchestratorResult:
    """Full result from an orchestrator run."""

    task: str
    success: bool
    intent: str = TaskIntent.UNKNOWN.value
    phases: list[dict[str, Any]] = field(default_factory=list)
    analyst_result: SubAgentResult | None = None
    implementer_result: SubAgentResult | None = None
    reviewer_result: SubAgentResult | None = None
    tool_results: list[dict[str, Any]] = field(default_factory=list)
    outcome: str = "success"
    verification: str = "not_applicable"
    approvals: list[ApprovalRequest] = field(default_factory=list)
    final_summary: str = ""
    error: str | None = None
    total_duration_ms: float = 0.0
    goal: dict[str, Any] = field(default_factory=dict)
    plan: list[dict[str, Any]] = field(default_factory=list)
    iterations: int = 0


class Orchestrator:
    """Schedule evidence-driven actions, verify candidates and bound retries."""

    def __init__(
        self,
        workspace_root: str,
        auto_approve_risk: RiskLevel = RiskLevel.LOW,
        approval_gate: _BaseGate | None = None,
        emit: EmitFn | None = None,
        max_iterations: int | None = None,
    ):
        self.workspace_root = workspace_root
        self.auto_approve_risk = auto_approve_risk
        # When no human is in the loop (demos / direct usage / tests), default
        # to AutoApproveGate so gated tools still run — but every auto-approval
        # is recorded as AUTO_APPROVED, making it visible and auditable.
        self.approval_gate: _BaseGate = approval_gate or AutoApproveGate()
        # Live SSE event sink shared with sub-agents (progress / tool_call).
        self._emit = emit
        self.max_iterations = max_iterations or get_settings().max_iterations
        self._budget = ModelBudget(self.max_iterations)
        self._candidates: dict[str, str] = {}

        def make_agent(cls):
            return cls(
                workspace_root, auto_approve_risk, self.approval_gate, emit,
                candidates=self._candidates, budget=self._budget,
            )

        self.analyst = make_agent(RepoAnalyst)
        self.implementer = make_agent(Implementer)
        self.reviewer = make_agent(Reviewer)
        self.approvals: list[ApprovalRequest] = []

        # Enforce tool-isolation invariant at construction time (was dead code).
        self._validate_sub_agent_tools(self.analyst.name, self.analyst.allowed_tools)
        self._validate_sub_agent_tools(self.implementer.name, self.implementer.allowed_tools)
        self._validate_sub_agent_tools(self.reviewer.name, self.reviewer.allowed_tools)

    def _emit_event(self, event_type: str, data: dict[str, Any]) -> None:
        """Push a live event to the SSE stream if a sink is wired in."""
        if self._emit is None:
            return
        try:
            self._emit(event_type, data)
        except Exception:  # never let SSE plumbing break the pipeline
            logger.debug("ORCHESTRATOR | emit failed", exc_info=True)

    # ── Sub-agent tool restrictions ────────────────────────

    def _validate_sub_agent_tools(self, agent_name: str, allowed: list[str]) -> None:
        """Ensure a sub-agent's tools are all on the permission whitelist.

        Raises ValueError if the sub-agent uses an unknown tool.  Called in
        __init__ so the isolation invariant is enforced, not just documented.
        """
        for tool_name in allowed:
            if not is_tool_allowed(tool_name):
                raise ValueError(
                    f"Sub-agent '{agent_name}' uses unknown tool '{tool_name}'"
                )

    async def _explore_references(self, result: OrchestratorResult, goal: Goal) -> str:
        """Independent contexts for explicitly referenced files, charged to the same budget."""
        files = list(dict.fromkeys(re.findall(r"(?:^|\s)@([^\s@，。]+)", result.task)))[:2]
        if len(files) < 2 or self._budget.remaining < 10 or self.auto_approve_risk == RiskLevel.NONE:
            return ""
        from app.models.provider import has_real_api_key
        settings = get_settings()
        if not has_real_api_key(settings.model_provider, settings.model_api_key):
            return ""
        self._goal_event(goal, "explore")
        self._emit_event("progress", {"message": "并行检查引用文件，汇总关键依赖与行为"})

        async def inspect(path):
            reader = RepoAnalyst(self.workspace_root, self.auto_approve_risk, self.approval_gate,
                                 self._emit, candidates=self._candidates, budget=self._budget)
            reader.answer_question = True
            reader.max_rounds = 1
            reader.name = "只读探索 · " + path
            return await reader.run(
                f"使用 read_file 只读检查 @{path}。围绕用户问题提取关键符号和依赖，最多 400 字。\n"
                + result.task
            )

        reports = await asyncio.gather(*(inspect(path) for path in files))
        notes = []
        for path, report in zip(files, reports):
            result.tool_results.extend(report.tool_calls)
            if report.success and any(c["success"] and c["tool"] == "read_file" for c in report.tool_calls):
                notes.append(f"{path} · {report.output[:750]}")
        return "\n并行探索记录（仅供参考）\n" + "\n".join(notes) if notes else ""

    async def _experience(self, task: str) -> str:
        from app.memory.long_term import search_memories
        try:
            entries = []
            async with asyncio.timeout(4):
                for collection in ("fix_patterns", "project_conventions", "user_preferences"):
                    matches = await search_memories(
                        task, collection, n_results=2,
                        workspace_root=None if collection == "user_preferences" else self.workspace_root,
                    )
                    entries.extend(m["content"][:400] for m in matches)
            return "\n历史参考（仅供查证）\n" + "\n".join(entries) if entries else ""
        except Exception:
            logger.debug("No memory available", exc_info=True)
            return ""

    def _goal_event(self, goal: Goal, phase: str, reason: str = "") -> dict:
        snapshot = goal.snapshot(phase, self._budget.remaining, reason=reason)
        self._emit_event("goal", snapshot)
        return snapshot

    async def _phase(self, result: OrchestratorResult, goal: Goal, phase: str,
                     agent: BaseSubAgent, context: str, reserve: int = 0) -> SubAgentResult:
        self._goal_event(goal, phase)
        self._budget.reserve = min(reserve, max(0, self._budget.remaining - 1))
        entry = {"phase": phase, "status": "running", "attempt": goal.attempts}
        result.phases.append(entry)
        try:
            step = await agent.run(context)
        except Exception as exc:
            step = SubAgentResult(agent.name, False, "", error=invocation_error(exc))
        finally:
            self._budget.reserve = 0
        result.tool_results.extend(step.tool_calls)
        entry.update(status="completed" if step.success else "failed",
                     output=step.output[:500], duration_ms=step.duration_ms, error=step.error)
        if step.degraded:
            result.outcome = "degraded"
        if not step.success:
            result.error = step.error or f"{agent.name}未完成"
        log_event(event_type="phase_complete", agent=agent.name, success=step.success,
                  duration_ms=step.duration_ms, extra={"phase": phase, "attempt": goal.attempts})
        return step

    async def _action(self, result: OrchestratorResult, name: str, args: dict, actor: str) -> dict:
        value = await execute_tool(
            ToolRegistry(self.workspace_root, self._candidates), name, args, agent=actor,
            gate=self.approval_gate, threshold=self.auto_approve_risk, emit=self._emit,
        )
        record = {"agent": actor, **value.to_dict()}
        result.tool_results.append(record)
        if not value.success and (name == "write_patch" or (value.error or "").startswith("Approval denied")):
            result.error = value.error or "写入失败"
        return record

    async def _single(self, result: OrchestratorResult, goal: Goal, context: str):
        """A JSON plan is another source of actions, subject to the same goal and evidence."""
        from app.agents.planner import planner_node
        self._goal_event(goal, "plan")
        state = {"task": result.task, "workspace_root": self.workspace_root, "context": context,
                 "iteration": goal.attempts - 1, "max_iterations": self.max_iterations}
        self._budget.consume()
        state = await planner_node(state)
        if state.get("degraded"):
            self._budget.remaining += 1
        if state.get("error"):
            result.error = state["error"]
            return
        if state.get("degraded"):
            result.outcome = "degraded"
        steps = state.get("plan", [])
        if len(steps) > 24:
            result.error = "单轮计划过长，已停止执行"
            return
        result.plan = steps

        def publish():
            self._emit_event("plan", {"steps": [
                {"id": str(i), "description": str(s.get("description", ""))[:240],
                 "tool_name": s.get("tool_name"), "status": s.get("status", "pending")}
                for i, s in enumerate(steps)
            ]})

        publish()
        for step in steps:
            name = step.get("tool_name")
            if not name:
                step["status"] = "completed"
                continue
            args = step.get("tool_args", {})
            if not is_tool_allowed(name) or not isinstance(args, dict):
                result.error = "计划中包含不可用的工具或参数"
                break
            record = await self._action(result, name, args, "单智能体")
            step["status"] = "completed" if record["success"] else "failed"
            if result.error or (name == "run_tests" and not record["success"]):
                break
        publish()

    async def _verify(self, result: OrchestratorResult, goal: Goal):
        """Complete mandatory checks even if a reviewer selected only a subset."""
        verdict, changes = goal.assess(result.tool_results)
        if not changes or result.error or verdict in {"blocked", "failed"}:
            return
        self._goal_event(goal, "verify")
        for command in goal.missing.copy():
            record = await self._action(result, "run_tests", {"command": command}, "目标验收")
            goal.assess(result.tool_results)
            if not record["success"]:
                break

    def _restore(self, result: OrchestratorResult, previous: list[dict]):
        _, changes = candidate_verdict(previous)
        root = Path(self.workspace_root).resolve()
        for target, data in changes.items():
            src = (root / data["file"]).resolve()
            if (not src.is_relative_to(root) or not (root / target).resolve().is_relative_to(root)
                    or not src.is_file() or file_hash(src) != data["sha256"]):
                raise ValueError("候选文件已变化，无法按原版本继续。请重新发起任务。")
            self._candidates[target] = data["file"]
            inherited = {"tool": "write_patch", "agent": "恢复已有候选", "success": True,
                         "data": {**data, "restored": True}, "duration_ms": 0, "risk_level": "low"}
            result.tool_results.append(inherited)
            self._emit_event("tool_call", inherited)

    async def run(self, task: str, *, context: str = "", read_only: bool = False,
                  single: bool = False, checks: list[str] | None = None,
                  resume: list[dict] | None = None) -> OrchestratorResult:
        started = time.perf_counter()
        self._candidates.clear()
        self._budget.remaining = self.max_iterations
        first = len(self.approval_gate.approvals)
        intent = TaskIntent.ANALYSIS if read_only else classify_task_intent(task)
        result = OrchestratorResult(task, True, intent=intent.value)
        modify = intent == TaskIntent.MODIFICATION
        checks_only = not read_only and intent == TaskIntent.UNKNOWN and bool(
            checks or re.search(r"运行测试|跑(?:一下)?测试|检查测试|\brun tests?\b", task.lower())
        )
        inspect_only = not modify and not checks_only
        root = Path(self.workspace_root)
        goal = Goal.create(root, checks) if not inspect_only else Goal([])
        self.analyst.answer_question = inspect_only
        if resume and not inspect_only:
            self._restore(result, resume)
        base = (context or task) + "\n当前用户要求\n" + task
        if goal.commands:
            base += "\n必须执行的验收命令\n" + "\n".join(goal.commands)
        if not self._candidates and (not single or inspect_only or checks_only):
            base += await self._experience(task)
            if not single:
                base += await self._explore_references(result, goal)
            result.analyst_result = await self._phase(
                result, goal, "analyze", self.analyst, base + handoff(result.tool_results),
                reserve=0 if inspect_only else 2,
            )
            base += "\n分析结论\n" + result.analyst_result.output[:3600]
        if checks_only and not result.error:
            if not goal.commands:
                result.error = "未发现可执行的项目测试，请添加验收命令"
            for command in goal.commands:
                record = await self._action(result, "run_tests", {"command": command}, "项目检查")
                if not record["success"]:
                    result.error = record["error"] or "项目检查未通过"
                    break
        elif inspect_only or result.error:
            result.phases.extend({"phase": name, "status": "skipped"}
                                 for name in ("implement", "review"))
        else:
            await self._drive(result, goal, base, modify, single)

        result.verification, changes = goal.assess(result.tool_results)
        if result.outcome == "degraded" and not changes:
            result.verification = goal.verdict = "not_applicable"
        if result.error:
            result.outcome = "partial" if changes else "failed"
        result.success = not result.error
        result.approvals = self.approvals = self.approval_gate.approvals[first:]
        result.phases.append({"phase": "done", "status": "completed" if result.success else "failed"})
        result.total_duration_ms = (time.perf_counter() - started) * 1000
        result.iterations = self.max_iterations - self._budget.remaining
        result.goal = self._goal_event(goal, "done" if result.success else "stopped", result.error or "")
        result.final_summary = self._answer(result, changes)
        if result.success and result.verification == "passed" and changes:
            from app.memory.long_term import extract_and_store_insights
            try:
                async with asyncio.timeout(4):
                    await extract_and_store_insights(
                        task=task, final_summary=result.final_summary,
                        files_involved=list(changes), workspace_root=self.workspace_root,
                    )
            except Exception:
                logger.warning("Experience storage unavailable")
        log_event(event_type="orchestrator_complete", agent="orchestrator", success=result.success,
                  duration_ms=result.total_duration_ms,
                  extra={"attempts": goal.attempts, "verification": result.verification})
        return result

    async def _drive(self, result: OrchestratorResult, goal: Goal, base: str,
                     modify: bool, single: bool):
        # Retry only a real assertion failure. A rejected action, missing runner,
        # unchanged draft or exhausted budget must not cause another write.
        restore = bool(self._candidates)
        last_versions = None
        repairs = 0
        while True:
            goal.attempts += 1
            context = base + handoff(result.tool_results)
            if repairs:
                context += "\n请根据上次失败用例修复当前候选。使用原目标路径，保留无关改动，不要削弱测试。"
            if goal.review_issue:
                context += "\n上一轮未满足的目标\n" + goal.review_issue
            if single and not restore:
                await self._single(result, goal, context)
            elif not restore:
                result.implementer_result = await self._phase(
                    result, goal, "repair" if repairs else "implement", self.implementer,
                    context, reserve=1,
                )
            if result.error:
                return

            _, changes = candidate_verdict(result.tool_results)
            versions = {p: d["sha256"] for p, d in changes.items()}
            if repairs and versions == last_versions:
                result.error = "回修没有产生新内容，已停止重复尝试"
                return
            last_versions = versions
            goal.review_issue = ""
            goal.assess(result.tool_results)
            if not single and not restore and (changes or result.outcome == "degraded" or not modify):
                if self._budget.remaining > 0 or result.outcome == "degraded":
                    impl = result.implementer_result
                    evidence = handoff(result.tool_results)
                    result.reviewer_result = await self._phase(
                        result, goal, "review", self.reviewer,
                        base + "\n实现说明\n" + (impl.output[:2000] if impl else "") + evidence,
                    )
            if result.error or result.outcome == "degraded":
                return
            if not changes:
                if modify:
                    if single and self._budget.remaining and goal.attempts < 3 and any(
                            c["tool"] in {"read_file", "search_code", "list_files"} and c["success"] for c in result.tool_results):
                        base += "\n已收集文件内容，请依据证据生成实际候选。"
                        continue
                    result.error = "未生成实际修改，无法确认目标已完成"
                elif any(not c["success"] for c in latest_runs(result.tool_results)):
                    result.error = "原项目检查未通过"
                return

            restore = False
            await self._verify(result, goal)
            if result.error:
                return
            reviewer = result.reviewer_result
            if reviewer and reviewer.output.strip().startswith("REVISE "):
                goal.review_issue = reviewer.output.strip()[7:807].strip()
            verdict, _ = goal.assess(result.tool_results)
            if verdict == "passed":
                return
            if reviewer:
                reviewer.success = False
                reviewer.error = goal.reason or ("候选版本测试失败" if verdict == "failed" else "候选版本尚未验证")
                result.phases[-1].update(status="failed", error=reviewer.error)
            if verdict == "blocked":
                result.error = goal.reason or "测试环境受阻"
                return
            if verdict != "failed" and not goal.review_issue:
                result.error = "候选版本尚未验证，请指定项目的验收命令" if not goal.commands else "候选版本尚未验证"
                return
            if repairs >= 2 or self._budget.remaining < 1:
                result.error = goal.review_issue or "候选版本测试失败，已达到本次回修或模型调用上限"
                return
            repairs += 1
            self._goal_event(goal, "repair", goal.review_issue or "测试未通过，正在根据失败用例调整候选")
            self._emit_event("progress", {"message": f"第 {repairs} 次回修，使用上一轮失败信息"})

    @staticmethod
    def _answer(result: OrchestratorResult, changes: dict) -> str:
        """Plain answers for questions. Edits get only their latest verified outcome."""
        analyst = result.analyst_result
        if result.outcome == "degraded":
            text = analyst.output if analyst else "离线模式仅执行已有规则，未生成修改。"
            if not account_id.get() and result.reviewer_result:
                # The command-line demo includes its baseline and approval transcript.
                approvals = " ".join(a.status.value for a in result.approvals)
                text += (f"\n\n规则模式 · {result.task}\n\n## 测试结果\n{result.reviewer_result.output}"
                         f"\n审批: {len(result.approvals)} 项 {approvals} · 耗时: {result.total_duration_ms:.0f}ms")
            return text[:16000]
        if not changes:
            if not result.error and latest_runs(result.tool_results):
                return "已在原项目运行并通过指定检查，未修改文件。"
            return (analyst.output[:16000] if analyst and analyst.output else
                    result.error or "已完成项目检查。")
        version = verification_summary(result.verification, changes)
        if result.verification != "passed" or result.error:
            return version
        details = result.implementer_result.output.strip() if result.implementer_result else ""
        return (details[:2800] + "\n\n" if details else "") + version
