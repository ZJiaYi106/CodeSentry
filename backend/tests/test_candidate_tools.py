"""Task-local drafts, isolated test runs and subprocess lifetime."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.tools.git_diff import GitDiffTool
from app.tools.registry import ToolRegistry
from app.tools.run_tests import RunTestsTool
from app.tools.write_patch import WritePatchTool

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def use_test_interpreter(monkeypatch):
    monkeypatch.setenv("PATH", str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"])


@pytest.mark.parametrize("name", ["src/a.py", "src/Makefile", "src/a.spec.ts"])
async def test_numbered_drafts_and_untracked_diffs(tmp_path, name):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    target = tmp_path / name
    target.parent.mkdir()
    target.write_text("original\n")
    subprocess.run(["git", "add", name], cwd=tmp_path, check=True)
    manual = target.with_name(f"{target.stem}.new{target.suffix}")
    manual.write_text("manual\n")
    writer = WritePatchTool(str(tmp_path))
    first = await writer.run(file_path=name, content="first\n")
    second = await writer.run(file_path=name, content="second\n")
    assert first.success and second.success
    assert target.read_text() == "original\n"
    assert manual.read_text() == "manual\n"
    assert (tmp_path / first.data["file"]).read_text() == "first\n"
    assert (tmp_path / second.data["file"]).read_text() == "second\n"
    assert "-original" in second.data["diff"] and "+second" in second.data["diff"]

    git = GitDiffTool(str(tmp_path))
    change = await git.run(path=name)
    assert change.success and not change.data["empty"]
    assert change.data["diff"] == second.data["diff"]
    assert (await git.run(path="unrelated")).data["empty"]
    assert "second" not in (await git.run(staged=True)).data["diff"]
    # Explicitly scoped reviews must not inherit a different task's drafts.
    assert (await GitDiffTool(str(tmp_path), candidates={}).run()).data["empty"]


async def test_candidate_scope_across_agents(tmp_path):
    (tmp_path / "a.py").write_text("n = 1\n")
    ledger = {}
    author = ToolRegistry(str(tmp_path), candidates=ledger)
    reviewer = ToolRegistry(str(tmp_path), candidates=ledger)
    first = await author.get("write_patch").run(file_path="a.py", content="n = 2\n")
    latest = await author.get("write_patch").run(file_path="a.py", content="n = 3\n")
    new = await author.get("write_patch").run(file_path="b.py", content="m = 4\n")
    assert ledger == {"a.py": latest.data["file"], "b.py": "b.py"}
    assert new.data["target_file"] == "b.py" and "--- /dev/null" in new.data["diff"]
    read = await reviewer.get("read_file").run(file_path="a.py")
    assert read.data["file"] == latest.data["file"]
    assert read.data["content"] == "n = 3\n"
    # A workspace may not be a Git checkout.
    changes = await reviewer.get("git_diff").run(candidates={"a.py": first.data["file"]})
    assert changes.success, changes.error
    assert changes.data["candidates"] == ledger
    assert "+n = 3" in changes.data["diff"] and "+m = 4" in changes.data["diff"]
    assert "+n = 2" not in changes.data["diff"]


@pytest.mark.parametrize("required_value", [1, 2])
async def test_runs_candidate_in_isolation(tmp_path, required_value):
    registry = ToolRegistry(str(tmp_path))
    (tmp_path / "a.py").write_text("n = 1\n")
    (tmp_path / "test_a.py").write_text(
        "from pathlib import Path\n"
        "from a import n\n"
        "def test_version():\n"
        "    Path('side-effect').touch()\n"
        "    assert not Path('a.new.py').exists()\n"
        "    assert not Path('.venv').exists()\n"
        "    assert not Path('node_modules').exists()\n"
        f"    assert n == {required_value}\n"
    )
    (tmp_path / ".venv").mkdir()
    (tmp_path / "node_modules").mkdir()
    write = await registry.get("write_patch").run(file_path="a.py", content="n = 2\n")
    tests = await registry.get("run_tests").run(
        command=f'python -m pytest -q "{tmp_path / "test_a.py"}"', candidates={},
    )
    assert tests.success == (required_value == 2), tests
    assert tests.data["exit_code"] == (0 if required_value == 2 else 1), tests
    assert tests.data["target"] == "candidate"
    assert tests.data["candidate_hashes"] == {"a.py": write.data["sha256"]}
    assert tests.data["candidates"] == {"a.py": "a.new.py"}
    assert (tmp_path / "a.py").read_text() == "n = 1\n"
    assert (tmp_path / "a.new.py").read_text() == "n = 2\n"
    assert not (tmp_path / "side-effect").exists()


async def test_missing_candidate_never_runs_baseline(tmp_path):
    (tmp_path / "a.py").write_text("n = 1\n")
    runner = RunTestsTool(str(tmp_path), candidates={"a.py": "a.new.py"})
    tests = await runner.run(command="python -m unittest")
    assert not tests.success and "Candidate unavailable" in tests.error
    assert "exit_code" not in tests.data


async def test_edit_during_verification_invalidates_result(tmp_path, monkeypatch):
    registry = ToolRegistry(str(tmp_path))
    write = await registry.get("write_patch").run(file_path="new.py", content="n = 1\n")
    snapshots = []

    async def fake_runner(args, *, cwd, **kwargs):
        snapshots.append(Path(cwd))
        assert (Path(cwd) / "new.py").read_text() == "n = 1\n"
        (tmp_path / "new.py").write_text("n = 2\n")
        return 0, b"passed", b""

    monkeypatch.setattr("app.tools.run_tests.run_process", fake_runner)
    result = await registry.get("run_tests").run(command="python -m unittest")
    assert not result.success and "changed" in result.error
    assert result.data["candidate_hashes"]["new.py"] == write.data["sha256"]
    assert not snapshots[0].exists()


async def test_cancellation_removes_snapshot(tmp_path, monkeypatch):
    registry = ToolRegistry(str(tmp_path))
    await registry.get("write_patch").run(file_path="module.py", content="n = 1\n")
    ready = asyncio.get_running_loop().create_future()

    async def wait_for_cancel(args, *, cwd, **kwargs):
        ready.set_result(Path(cwd))
        await asyncio.sleep(5)

    monkeypatch.setattr("app.tools.run_tests.run_process", wait_for_cancel)
    task = asyncio.create_task(registry.get("run_tests").run(command="python -m unittest"))
    snapshot = await asyncio.wait_for(ready, 3)
    assert snapshot.is_dir()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not snapshot.exists()


async def test_timeout_stops_test_process(tmp_path):
    (tmp_path / "test_slow.py").write_text(
        "from pathlib import Path\nimport time\n"
        "Path('started').touch()\n"
        "time.sleep(1.5)\n"
        "Path('late').touch()\n"
    )
    result = await RunTestsTool(str(tmp_path)).run(
        command="python -m unittest test_slow", timeout_seconds=1,
    )
    assert not result.success and "timed out" in result.error
    assert (tmp_path / "started").exists()
    await asyncio.sleep(1)
    assert not (tmp_path / "late").exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX process-group behavior")
async def test_cancelling_git_reaps_descendants(tmp_path, monkeypatch):
    # Simulate git and a helper that ignores the initial graceful signal.
    fake_git = tmp_path / "git"
    fake_git.write_text(
        "#!/usr/bin/env python\n"
        "import subprocess, sys\n"
        "subprocess.run([sys.executable, 'helper.py'])\n"
    )
    fake_git.chmod(0o755)
    (tmp_path / "helper.py").write_text(
        "from pathlib import Path\nimport signal, time\n"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "Path('started').touch()\n"
        "time.sleep(1)\n"
        "Path('late').touch()\n"
    )
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    task = asyncio.create_task(GitDiffTool(str(tmp_path)).run())
    try:
        async with asyncio.timeout(5):
            while not (tmp_path / "started").exists():
                await asyncio.sleep(0.01)
    finally:
        task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await asyncio.sleep(1.1)
    assert not (tmp_path / "late").exists()
