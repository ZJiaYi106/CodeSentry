"""Integration tests — verify all 3 demos run end-to-end."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

# Path to demo workspace files
DEMOS_ROOT = Path(__file__).parent.parent.parent / "demos"


class TestDemo1FixTypo:
    @pytest.mark.asyncio
    async def test_demo1_workflow_completes(self, tmp_path):
        """Demo 1: Orchestrator runs all 4 phases on the typo-fix workspace."""
        from app.agents.orchestrator import Orchestrator

        demo_dir = DEMOS_ROOT / "demo1_fix_typo" / "workspace"
        work_dir = tmp_path
        shutil.copytree(demo_dir, work_dir, dirs_exist_ok=True)

        orch = Orchestrator(workspace_root=str(work_dir))
        result = await orch.run("Fix the variable name typos in utils.py")

        assert result.success
        assert result.outcome == "degraded"
        assert result.verification == "not_applicable"
        tests = [call for call in result.tool_results if call["tool"] == "run_tests"]
        assert len(tests) == 1 and not tests[0]["success"]
        assert tests[0]["data"]["exit_code"] == 1
        assert result.analyst_result is not None
        assert result.implementer_result is not None
        assert result.reviewer_result is not None
        assert result.total_duration_ms > 0
        assert len(result.final_summary) > 100

        # Verify phase ordering
        phases = [p["phase"] for p in result.phases if p["status"] == "completed"]
        assert "analyze" in phases
        assert "implement" in phases
        assert "review" in phases
        assert "done" in phases

    @pytest.mark.asyncio
    async def test_demo1_files_unchanged_without_llm(self, tmp_path):
        """Without an LLM, the fallback mode should not modify files."""
        from app.agents.orchestrator import Orchestrator

        demo_dir = DEMOS_ROOT / "demo1_fix_typo" / "workspace"
        work_dir = tmp_path
        shutil.copytree(demo_dir, work_dir, dirs_exist_ok=True)

        original = (work_dir / "utils.py").read_text(encoding="utf-8")

        orch = Orchestrator(workspace_root=str(work_dir))
        await orch.run("Fix typos")

        after = (work_dir / "utils.py").read_text(encoding="utf-8")
        # Fallback mode describes changes but doesn't apply them
        # (with a real API key and approval, it would)
        assert after == original


class TestDemo2AddDocstring:
    @pytest.mark.asyncio
    async def test_demo2_workflow_completes(self, tmp_path):
        """Demo 2: Orchestrator runs on the docstring workspace."""
        from app.agents.orchestrator import Orchestrator

        demo_dir = DEMOS_ROOT / "demo2_add_docstring" / "workspace"
        work_dir = tmp_path
        shutil.copytree(demo_dir, work_dir, dirs_exist_ok=True)

        orch = Orchestrator(workspace_root=str(work_dir))
        result = await orch.run("Add docstrings to all functions in calculator.py")

        assert result.success
        assert result.total_duration_ms > 0


class TestDemo3Refactor:
    @pytest.mark.asyncio
    async def test_demo3_workflow_completes(self, tmp_path):
        """Demo 3: Orchestrator runs on the refactor workspace."""
        from app.agents.orchestrator import Orchestrator

        demo_dir = DEMOS_ROOT / "demo3_refactor" / "workspace"
        work_dir = tmp_path
        shutil.copytree(demo_dir, work_dir, dirs_exist_ok=True)

        orch = Orchestrator(workspace_root=str(work_dir))
        result = await orch.run(
            "Refactor process_user_data() into smaller helper functions"
        )

        assert result.success
        assert result.total_duration_ms > 0
        assert "Refactor" in result.final_summary or "refactor" in result.final_summary.lower()


class TestDemoIntegration:
    """End-to-end checks for the offline demo workflow."""

    @pytest.mark.asyncio
    async def test_only_verified_changes_create_fix_memories(self, tmp_path):
        """Offline reports must not count unmodified code as a successful fix."""
        from app.agents.orchestrator import Orchestrator
        from app.memory.long_term import search_memories, store_memory

        demo_dir = DEMOS_ROOT / "demo1_fix_typo" / "workspace"
        work_dir = tmp_path
        shutil.copytree(demo_dir, work_dir, dirs_exist_ok=True)
        previous = await store_memory("Previous typo fix", workspace_root=str(work_dir))

        orch1 = Orchestrator(workspace_root=str(work_dir))
        result1 = await orch1.run("Fix the bug with variable name typo in utils.py")
        assert result1.success

        orch2 = Orchestrator(workspace_root=str(work_dir))
        result2 = await orch2.run("Fix typo bug in variable names")
        assert result2.success

        results = await search_memories(
            "typo bug variable", "fix_patterns", workspace_root=str(work_dir)
        )
        assert [item["id"] for item in results] == [previous]
