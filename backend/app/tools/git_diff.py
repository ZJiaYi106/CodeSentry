"""View git diff within the workspace (read-only)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from app.config import account_id
from app.tools.base import BaseTool, RiskLevel, ToolParameter, ToolResult
from app.tools.candidates import DIFF_LIMIT, TEXT_LIMIT, draft_origin, proposal_diff
from app.tools.process import run_process


class GitDiffTool(BaseTool):
    name = "git_diff"
    description = (
        "Show this task's candidate diffs and unstaged git changes. "
        "Use staged=true to show only changes staged in git."
    )
    risk_level = RiskLevel.LOW
    parameters = [
        ToolParameter(name="staged", type="boolean", description="Show only staged changes (default: false)", required=False, default=False),
        ToolParameter(name="path", description="Limit diff to a specific file/path", required=False),
    ]

    async def _discover_drafts(self) -> dict[str, str]:
        """Standalone diff of a repo without a task ledger. Never auto-apply these."""
        code, files, _ = await run_process(
            ["git", "ls-files", "-z", "--others", "--exclude-standard", "--",
             "*.new", "*.new.*", "*.new-*"],
            cwd=self.workspace_root, timeout=15,
        )
        if code:
            return {}
        latest: dict[str, tuple[int, str]] = {}
        for name in os.fsdecode(files).split("\0"):
            file = Path(name)
            parsed = draft_origin(file)
            if not parsed:
                continue
            original, version = parsed
            source = Path(self.workspace_root) / original
            draft = Path(self.workspace_root) / file
            if not source.is_file() or source.is_symlink() or draft.is_symlink():
                continue
            key = str(original)
            if key not in latest or version > latest[key][0]:
                latest[key] = (version, str(file))
        return {target: file for target, (_, file) in latest.items()}

    async def execute(self, **kwargs: Any) -> ToolResult:
        staged = bool(kwargs.get("staged", False))
        path: str | None = kwargs.get("path")
        root = Path(self.workspace_root)
        cmd = ["git", "--literal-pathspecs", "diff"]
        if staged:
            cmd.append("--staged")
        cmd.extend(["--", os.path.relpath(path, root) if path else "."])

        git_error = None
        candidates = {} if staged else self.candidates
        if account_id.get():
            # Imported projects are file snapshots without repository metadata.
            # Never search for a parent checkout on the service host.
            stdout = b""
        else:
            try:
                code, stdout, stderr = await run_process(cmd, cwd=self.workspace_root, timeout=15)
                if code:
                    git_error = stderr.decode(errors="replace").strip()[:500] or f"git diff exited {code}"
                elif candidates is None:
                    candidates = await self._discover_drafts()
            except TimeoutError:
                return ToolResult(self.name, False, error="git diff timed out")
            except FileNotFoundError:
                git_error = "git is not installed or not on PATH"

        # Always put the active task's proposals first, even in a non-Git
        # workspace or a checkout with unrelated, large local modifications.
        selected: dict[str, str] = {}
        preview = ""
        for target, candidate in (candidates or {}).items():
            original = Path(self._resolve_path(target))
            file = Path(self._resolve_path(candidate))
            if path and not (original.is_relative_to(path) or file.is_relative_to(path)):
                continue
            selected[target] = candidate
            if len(preview) < DIFF_LIMIT:
                with file.open("rb") as src:
                    preview += proposal_diff(root, target, candidate, src.read(TEXT_LIMIT + 1))
        if git_error and not selected:
            return ToolResult(self.name, False, error=git_error)
        if not git_error:
            preview += stdout[:DIFF_LIMIT].decode(errors="replace")
        return ToolResult(
            tool_name=self.name,
            success=True,
            data={
                "staged": staged,
                "path": path,
                "diff": preview[:DIFF_LIMIT],
                "empty": not preview.strip(),
                "candidates": selected,
                "git_error": git_error,
            },
        )
