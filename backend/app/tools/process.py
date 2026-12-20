"""Shared subprocess lifetime for git and test invocations."""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
from contextlib import suppress


async def _stop_tree(proc: asyncio.subprocess.Process, output: asyncio.Task) -> None:
    """Signal the whole group, drain pipes, then reap the process."""
    if os.name == "posix":
        with suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGTERM)
        # A child may still hold a pipe after the group leader exits.
        await asyncio.wait([output], timeout=0.5)
        with suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
    elif proc.returncode is None:
        # Windows' Process.terminate alone leaves children of npm/make running.
        with suppress(OSError, subprocess.TimeoutExpired):
            await asyncio.to_thread(
                subprocess.run, ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True, timeout=5,
            )
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                proc.kill()
    await output
    await proc.wait()


async def run_process(
    args: list[str], *, cwd: str, timeout: float, env: dict[str, str] | None = None,
) -> tuple[int, bytes, bytes]:
    """Return exit status and streams. Cancellation cleans up before propagating."""
    start = asyncio.create_task(asyncio.create_subprocess_exec(
        *args, cwd=cwd, env=env, start_new_session=os.name == "posix",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    ))
    output = None
    try:
        async with asyncio.timeout(timeout):
            proc = await asyncio.shield(start)
            output = asyncio.create_task(proc.communicate())
            stdout, stderr = await asyncio.shield(output)
            return await proc.wait(), stdout, stderr
    except (TimeoutError, asyncio.CancelledError):
        # Also account for cancellation between fork and asyncio returning
        # the process handle. Keep communicating until all pipes are drained.
        proc = await start
        if output is None:
            output = asyncio.create_task(proc.communicate())
        await _stop_tree(proc, output)
        raise
