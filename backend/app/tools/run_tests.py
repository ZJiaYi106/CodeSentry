"""Run test commands within the workspace.

Medium risk — launches whitelisted test frameworks directly.
"""

from __future__ import annotations

import asyncio
import os
import re
import secrets
import shlex
from pathlib import Path
from typing import Any

from app.config import account_id, get_settings
from app.tools.base import BaseTool, RiskLevel, ToolParameter, ToolResult
from app.tools.candidates import file_hash, review_workspace
from app.tools.process import run_process

ALLOWED_COMMANDS = {
    "pytest",
    "python -m pytest",
    "python -m unittest",
    "npm test",
    "npm run test",
    "go test",
    "cargo test",
    "make test",
    "tox",
    "nox",
}

# Pre-split allowed base commands into token tuples for exact matching.
_ALLOWED_TOKEN_PREFIXES: list[tuple[str, ...]] = [
    tuple(cmd.split()) for cmd in sorted(ALLOWED_COMMANDS, key=len, reverse=True)
]

# Shell metacharacters that would allow command chaining / substitution.
# Their presence is rejected outright — test commands must be a single
# whitelist command followed by arguments, never a shell pipeline.
SHELL_META = set(";&|`$()<>\\\n\r")


async def run_account_tests(tokens: list[str], cwd: Path, timeout: int):
    """Never execute user project code with the host process's permissions."""
    image = get_settings().account_test_image
    if not image:
        raise ValueError("未启用隔离测试容器。请管理员配置 ACCOUNT_TEST_IMAGE。")
    name = "codesentry-" + secrets.token_hex(12)
    args = [
        "docker", "run", "--rm", "--pull=never", "--name", name, "--network=none",
        "--cap-drop=ALL", "--security-opt=no-new-privileges", "--pids-limit=128",
        "--memory=512m", "--cpus=1", "--read-only", "--tmpfs", "/tmp:rw,size=128m",
        "--mount", f"type=bind,src={cwd},dst=/workspace,readonly",
        "--workdir", "/workspace", "--env", "HOME=/tmp", "--env", "PYTHONDONTWRITEBYTECODE=1",
        "--entrypoint", tokens[0], image, *tokens[1:],
    ]
    try:
        return await run_process(args, cwd=str(cwd), timeout=timeout)
    except (TimeoutError, asyncio.CancelledError):
        try:
            await run_process(["docker", "rm", "-f", name], cwd=str(cwd), timeout=5)
        except (OSError, TimeoutError):
            pass
        raise


class RunTestsTool(BaseTool):
    name = "run_tests"
    description = (
        "Run tests on this task's candidates under their original names in a temporary copy. "
        "With no candidates, run in the workspace. "
        "Only whitelisted test frameworks are allowed."
    )
    risk_level = RiskLevel.MEDIUM
    parameters = [
        ToolParameter(name="command", description="Test command to run (e.g. 'pytest', 'python -m pytest tests/')"),
        ToolParameter(name="timeout_seconds", type="integer", description="Max execution time in seconds", required=False, default=60),
    ]

    async def execute(self, **kwargs: Any) -> ToolResult:
        command: str = kwargs.get("command", "")
        timeout: int = int(kwargs.get("timeout_seconds", 60))

        if timeout <= 0:
            return ToolResult(self.name, False, error="timeout_seconds must be positive.")
        if any(ch in command for ch in SHELL_META):
            return ToolResult(
                tool_name=self.name,
                success=False,
                error=(
                    "Command rejected: contains shell metacharacters "
                    f"({sorted(c for c in SHELL_META if c in command)}). "
                    "Only a single whitelisted test command plus arguments is allowed."
                ),
            )

        try:
            tokens = shlex.split(command)
        except ValueError as exc:
            return ToolResult(
                tool_name=self.name,
                success=False,
                error=f"Command could not be parsed: {exc}",
            )

        if not tokens:
            return ToolResult(
                tool_name=self.name,
                success=False,
                error="Command is empty.",
            )

        # The leading tokens must exactly match one of the allowed base commands.
        if not any(
            tuple(tokens[: len(prefix)]) == prefix for prefix in _ALLOWED_TOKEN_PREFIXES
        ):
            return ToolResult(
                tool_name=self.name,
                success=False,
                error=(
                    f"Command '{tokens[0]}' is not in the allowed test command whitelist. "
                    f"Allowed: {', '.join(sorted(ALLOWED_COMMANDS))}"
                ),
            )

        candidates = dict(self.candidates or {})
        data = {
            "command": command,
            "target": "candidate" if candidates else "workspace",
            "candidates": candidates,
            "candidate_hashes": {},
        }
        root = Path(self.workspace_root)
        try:
            async with review_workspace(root, candidates) as (cwd, versions):
                data["candidate_hashes"] = versions
                env = None
                if candidates:
                    # Absolute workspace paths must point to the snapshot too.
                    def rebase(arg: str) -> str:
                        if arg == str(root):
                            return str(cwd)
                        return arg.replace(str(root) + os.sep, str(cwd) + os.sep)

                    tokens = [rebase(arg) for arg in tokens]
                    env = dict(os.environ, PWD=str(cwd))
                    if "PYTHONPATH" in env:
                        paths = env["PYTHONPATH"].split(os.pathsep)
                        env["PYTHONPATH"] = os.pathsep.join(map(rebase, paths))

                if account_id.get():
                    code, stdout, stderr = await run_account_tests(tokens, cwd, timeout)
                else:
                    code, stdout, stderr = await run_process(
                        tokens, cwd=str(cwd), timeout=timeout, env=env,
                    )
                data.update(
                    exit_code=code, stdout=stdout.decode(errors="replace")[-10_000:],
                    stderr=stderr.decode(errors="replace")[-5_000:],
                )
                changed = any(
                    file_hash(root / candidate) != versions[target]
                    or file_hash(cwd / target) != versions[target]
                    for target, candidate in candidates.items()
                )
                if changed or (candidates and self.candidates != candidates):
                    return ToolResult(self.name, False, data, "Candidates changed during testing.")
        except TimeoutError:
            data["blocked"] = True
            return ToolResult(self.name, False, data, f"Test command timed out after {timeout}s")
        except (OSError, ValueError) as exc:
            data["blocked"] = True
            return ToolResult(self.name, False, data, f"Failed to run command: {exc}")
        output = data["stdout"] + "\n" + data["stderr"]
        pytest = tokens[0] == "pytest" or tokens[:3] == ["python", "-m", "pytest"]
        issue = None
        if account_id.get() and code in (125, 126, 127):
            issue = "隔离测试环境启动失败或缺少所选运行器"
        elif (pytest and code in (2, 3, 4, 5)) or re.search(
            r"ModuleNotFoundError:|Cannot find module |No tests found|Ran 0 tests\b", output
        ):
            issue = "未收集到可运行的测试或测试环境缺少依赖"
        elif pytest and not code and not re.search(r"\b[1-9]\d* passed\b", output):
            issue = "未取得实际执行的 pytest 通过记录"
        if issue:
            data["blocked"] = True
            return ToolResult(self.name, False, data, issue)
        error = None if code == 0 else f"Test command exited with status {code}"
        return ToolResult(self.name, code == 0, data, error)
