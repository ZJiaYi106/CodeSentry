"""Implementer — restricted write sub-agent for code modifications.

Uses LLM with tool calling to understand code and propose changes.
ALL writes go through the Orchestrator's approval gate.
"""

from __future__ import annotations

import re

from app.agents.base_agent import BaseSubAgent
from app.config import account_id


# File-like tokens we can spot in a task description for the rule-based fallback.
_FILE_RE = re.compile(
    r"([A-Za-z0-9_.\-/\\]+\.(?:py|js|ts|tsx|jsx|go|rs|java|c|cc|cpp|h|hpp|rb|php"
    r"|json|yaml|yml|toml|md|txt|cfg|ini|env))"
)


class Implementer(BaseSubAgent):
    """Restricted agent that proposes and (with approval) applies code changes.

    Allowed tools:
      - read_file: understand the code to modify
      - write_patch: propose/modify files (REQUIRES Orchestrator approval)

    The Implementer CANNOT directly execute write_patch — it must go through
    the Orchestrator's approval flow.
    """

    name = "代码实现者"
    description = "根据任务需求和仓库分析师的分析结果实现代码变更，所有写入操作需经编排器批准。"
    allowed_tools = ["read_file", "write_patch"]

    @property
    def system_prompt(self) -> str:
        return (
            "你是 CodeSentry 的代码实现者子智能体。"
            "你的任务是根据用户需求进行代码修改。\n\n"
            "可用工具：\n"
            "- read_file：读取文件内容。先用它理解需要修改的代码。\n"
            "- write_patch：将新内容写入文件。若目标文件已存在，改动会写入新文件「原名.new.扩展名」（如 a.cpp → a.new.cpp），"
            "重名时会分配新版本号，请按工具返回的实际路径报告。原文件保持不变，若文件不存在则直接创建。这是唯一修改文件的方式。\n\n"
            "规则：\n"
            "1. 先用 read_file 理解需要变更的文件。\n"
            "2. 思考需要什么变更，先用中文解释你的方案。\n"
            "3. 小改动用 write_patch(file_path, old_text, content) 唯一原文替换。创建文件或重写可省略 old_text。始终对目标路径操作，read_file 会返回最新候选。\n"
            "4. 精准修改——只改完成任务必需的部分。\n"
            "5. 修改完成后用中文总结你改了什么以及为什么。\n"
            "6. 如果任务是只读的（只是查询信息），说明无需修改并提供相关信息。\n\n"
            "⚠️ 注意：write_patch 需要编排器批准后才会真正生效。"
        )

    async def _rule_based_run(self, task_context: str) -> str:
        """Deterministic proposal fallback when the LLM is unavailable.

        Only reads files and describes what would change — never writes,
        because there is no LLM to verify the edit is correct.
        """
        if account_id.get():
            return "当前任务使用离线模式，未生成补丁。选择模型后可以继续处理。"
        seen = list(dict.fromkeys(m for m in _FILE_RE.findall(task_context)))

        lines = [
            f"[{self.name}] No LLM configured — rule-based proposal (no changes applied):",
            "",
            "## Proposed Changes",
            "",
        ]

        if seen:
            for f in seen:
                rd = await self._tool("read_file", file_path=f, limit=50)
                if rd.success:
                    content = (rd.data or {}).get("content", "")
                    lines.append(
                        f"- Would modify `{f}` ({len(content.splitlines())} lines read)"
                    )
                else:
                    lines.append(f"- `{f}` could not be read: {rd.error}")
            lines.append("")
            lines.append("(LLM unavailable — patch generation skipped; nothing was written.)")
        else:
            lines.append("- No specific file identified from the task text.")
            lines.append("")

        lines.extend([
            "",
            "## Approval",
            "",
            "ORCHESTRATOR APPROVAL REQUIRED for any write_patch.",
        ])
        return "\n".join(lines)
