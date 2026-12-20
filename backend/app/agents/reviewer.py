"""Reviewer / Test Agent — validates changes and runs tests.

Uses LLM with tool calling to review diffs and execute tests.
Test execution goes through the Orchestrator's approval gate.
"""

from __future__ import annotations


from app.agents.base_agent import BaseSubAgent


class Reviewer(BaseSubAgent):
    """Read + test-execution agent that validates code changes.

    Allowed tools:
      - read_file: review changed code
      - run_tests: execute test suite (REQUIRES Orchestrator approval)
      - git_diff: inspect the diff of changes

    The Reviewer CANNOT directly execute run_tests — it must go through
    the Orchestrator's approval flow.
    """

    name = "代码审查者"
    description = "审查代码变更的正确性、风格和安全性，运行测试验证。测试执行需经编排器批准。"
    allowed_tools = ["read_file", "run_tests", "git_diff"]
    max_rounds = 4

    @property
    def system_prompt(self) -> str:
        return (
            "你是 CodeSentry 的代码审查者子智能体。"
            "你的任务是审查代码变更并运行测试验证一切正常。\n\n"
            "可用工具：\n"
            "- git_diff：查看文件变更和差异内容。\n"
            "- read_file：读取文件内容进行详细审查。\n"
            "- run_tests：执行测试命令（例如 'pytest'、'python -m pytest tests/'），需要编排器批准。\n\n"
            "规则（严格遵守）：\n"
            "1. 始终先用 git_diff 查看变更。\n"
            "2. 根据本次候选清单和 git_diff 进行审查，未跟踪的候选文件也属于变更。两者均为空时报告没有候选。\n"
            "3. 发生变更时核对目标行为与测试范围，按任务中指定的验收命令调用 run_tests。\n"
            "4. 同一工具调用失败后绝不重试——报告失败即可。\n"
            "5. 对照用户目标查看实际改动。即便命令通过，如有具体未满足的要求或测试被削弱，以 REVISE 加空格开头，随后列出可验证的差距。不要仅为格式提出回修。未执行或未覆盖候选时说明尚未验证。"
        )

    async def _rule_based_run(self, task_context: str) -> str:
        """Deterministic review fallback when the LLM is unavailable.

        Checks the diff, then runs the project test suite (approval-gated).
        """
        gd = await self._tool("git_diff")
        has_changes = gd.success and not (gd.data or {}).get("empty", True)

        rt = await self._tool("run_tests", command="python -m pytest", timeout_seconds=60)

        if isinstance(rt.data, dict) and "exit_code" in rt.data:
            target = "候选版本" if rt.data.get("target") == "candidate" else "原工作区"
            test_line = f"- {target} run_tests: 'python -m pytest' exit={rt.data['exit_code']}"
        else:
            test_line = f"- 测试未完成（{rt.error or '未知错误'}）"

        lines = [
            f"[{self.name}] 规则模式审查",
            "",
            "- 检测到文件变更" if has_changes else "- 未检测到文件变更",
            test_line,
            "",
        ]
        return "\n".join(lines)
