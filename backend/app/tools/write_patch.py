"""Controlled file write / patch application tool.

HIGH risk — modifies files.  All calls must be approved.

Behavior:
  - Target file does NOT exist → the new content is written directly to it.
  - Target file EXISTS → the original is left untouched and the new content
    is written to a sibling file named '<name>.new.<ext>' (e.g. a.cpp →
    a.new.cpp). This keeps the original as an implicit backup and makes
    AI-proposed changes easy to review before adopting them.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from app.tools.base import BaseTool, RiskLevel, ToolParameter, ToolResult
from app.tools.candidates import draft_paths, proposal_diff


class WritePatchTool(BaseTool):
    name = "write_patch"
    description = (
        "Write a file or use old_text with content as its exact replacement. "
        "For partial edits old_text must match once in the current candidate or original. "
        "If the target file already exists, the new content is written to a NEW "
        "sibling file named '<name>.new.<ext>' (e.g. a.cpp -> a.new.cpp) and the "
        "original file is left untouched. Existing drafts are kept with numbered "
        "names for later versions. A new file is created at the given path."
    )
    risk_level = RiskLevel.HIGH
    parameters = [
        ToolParameter(name="file_path", description="Path to the file to write, relative to workspace root"),
        ToolParameter(name="content", description="Full new content, or replacement when old_text is set"),
        ToolParameter(name="old_text", description="Unique literal text to replace", required=False),
    ]

    async def execute(self, **kwargs: Any) -> ToolResult:
        root = Path(self.workspace_root)
        # BaseTool.run resolves the target before calling execute.
        path = Path(kwargs["file_path"])
        target = str(path.relative_to(root))
        content: str = kwargs["content"]
        old_text = kwargs.get("old_text")
        if old_text is not None:
            current = (self.candidates or {}).get(target, target)
            src = Path(self._resolve_path(current))
            if not old_text or not src.is_file() or src.stat().st_size > 2_000_000:
                return ToolResult(self.name, False, error="局部编辑需要已有文本文件和非空原文")
            before = src.read_bytes().decode("utf-8")
            if before.count(old_text) != 1:
                return ToolResult(self.name, False, error="原文必须唯一匹配，请重新读取文件后再编辑")
            content = before.replace(old_text, content, 1)
        encoded = content.encode("utf-8")
        if path.exists() and not path.is_file():
            return ToolResult(self.name, False, error=f"Not a regular file: {target}")

        if path.is_file() and path.stat().st_size == len(encoded) and path.read_bytes() == encoded:
            return ToolResult(self.name, False, error="内容与原文件相同，没有实际变更")

        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            # Exclusive creation also covers a second writer arriving between
            # selecting the draft name and opening it.
            for dest in draft_paths(path):
                try:
                    with dest.open("xb") as fh:
                        fh.write(encoded)
                    break
                except FileExistsError:
                    continue
        except OSError as exc:
            return ToolResult(tool_name=self.name, success=False, error=f"Write failed: {exc}")

        candidate = str(dest.relative_to(root))
        existed = candidate != target
        if self.candidates is not None:
            self.candidates[target] = candidate
        return ToolResult(
            tool_name=self.name,
            success=True,
            data={
                "file": candidate,
                "target_file": target,
                "original_file": target if existed else None,
                "diff": proposal_diff(root, target, candidate, encoded),
                "sha256": hashlib.sha256(encoded).hexdigest(),
                "existed_before": existed,
                "created_new_variant": existed,
                "original_untouched": existed,
                "size_bytes": len(encoded),
                "lines_written": len(content.splitlines()),
            },
        )
