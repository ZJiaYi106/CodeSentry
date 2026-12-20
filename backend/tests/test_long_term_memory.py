"""Tests for long-term memory — ChromaDB vector store."""

from __future__ import annotations

import asyncio
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch

import pytest
from langchain_core.messages import AIMessage

from app.memory import long_term
from app.memory.long_term import (
    MemoryEntry,
    _search_fallback,
    clear_collection,
    extract_and_store_insights,
    get_collection_stats,
    search_memories,
    store_memory,
)


# ── MemoryEntry ────────────────────────────────────────────

class TestMemoryEntry:
    def test_defaults(self):
        entry = MemoryEntry(content="test memory")
        assert entry.collection == "fix_patterns"
        assert len(entry.id) > 0
        assert entry.content == "test memory"

    def test_custom_collection(self):
        entry = MemoryEntry(
            collection="user_preferences",
            content="prefer pytest",
            metadata={"user": "dev1"},
        )
        assert entry.collection == "user_preferences"
        assert entry.metadata["user"] == "dev1"


# ── Fallback Search ────────────────────────────────────────

class TestFallbackSearch:
    def _add_entry(self, collection: str, content: str, **meta) -> None:
        long_term._fallback_memory.append(MemoryEntry(
            collection=collection,
            content=content,
            metadata=meta,
        ))

    def test_keyword_match(self):
        self._add_entry("fix_patterns",
            "Fixed a NullPointerException by adding null check in login handler",
            task_type="bug_fix")
        self._add_entry("fix_patterns",
            "Refactored database connection pool for performance",
            task_type="refactor")

        results = _search_fallback("null check login", "fix_patterns", 3)
        assert len(results) == 1
        assert "NullPointerException" in results[0]["content"]

    def test_no_match_returns_empty(self):
        self._add_entry("fix_patterns", "Fixed CSS layout issue")
        results = _search_fallback("database connection", "fix_patterns", 3)
        assert len(results) == 0

    def test_respects_collection_filter(self):
        self._add_entry("fix_patterns", "fix login bug")
        self._add_entry("user_preferences", "prefer tabs over spaces")

        results = _search_fallback("login", "fix_patterns", 3)
        assert len(results) >= 1, f"Got {len(results)} results"
        assert all("login" in r["content"] for r in results)

        results = _search_fallback("login", "user_preferences", 3)
        assert len(results) == 0


# ── Store & Search ─────────────────────────────────────────

class TestStoreAndSearch:
    @pytest.mark.asyncio
    async def test_search_propagates_shutdown_when_worker_has_just_finished(self, monkeypatch):
        # The worker returns and shutdown requests cancellation in the same loop tick.
        def finishing_worker(fn):
            loop = asyncio.get_running_loop()
            done = loop.create_future()
            loop.call_soon(done.set_result, None)
            loop.call_soon(asyncio.current_task().cancel)
            return done

        monkeypatch.setattr(asyncio, "to_thread", finishing_worker)
        search = asyncio.create_task(search_memories("demo"))
        with pytest.raises(asyncio.CancelledError):
            await search

    @pytest.mark.asyncio
    async def test_offline_mode_never_opens_any_database(self):
        await store_memory("demo")
        await search_memories("demo")
        await get_collection_stats()
        long_term._get_chroma_client.assert_not_called()

    @pytest.mark.asyncio
    async def test_fallback_storage_bounds_and_targeted_cleanup(self, monkeypatch):
        monkeypatch.setattr(long_term, "MAX_FALLBACK_MEMORIES", 2)
        await store_memory("old")
        keep = await store_memory("demo" * 10000, metadata={"files": "x" * 10000}, workspace_root="/a")
        remove = await store_memory("new")
        assert [m.id for m in long_term._fallback_memory] == [keep, remove]
        assert len(long_term._fallback_memory[0].content) <= long_term.MAX_FALLBACK_CHARS
        assert long_term._fallback_memory[0].metadata == {"workspace": "/a", "truncated": True}
        assert not await search_memories("demo", workspace_root="/b")
        assert await clear_collection("fix_patterns", True, ids=[]) == 0
        assert await clear_collection("fix_patterns", True, ids=[remove]) == 1
        assert [m.id for m in long_term._fallback_memory] == [keep]

    @pytest.mark.asyncio
    async def test_store_and_retrieve(self):
        mem_id = await store_memory(
            content="Fixed off-by-one error in pagination logic by adjusting boundary check",
            collection="fix_patterns",
            metadata={"task_type": "bug_fix", "language": "python"},
        )
        assert len(mem_id) > 0

        results = await search_memories("off by one pagination boundary", "fix_patterns", n_results=3)
        # At minimum the fallback should find it
        assert len(results) >= 1

    @pytest.mark.asyncio
    async def test_store_in_project_conventions(self):
        mem_id = await store_memory(
            content="This project uses snake_case for all Python functions",
            collection="project_conventions",
        )
        assert len(mem_id) > 0

        results = await search_memories("snake case functions", "project_conventions", n_results=3)
        assert len(results) >= 1

    @pytest.mark.asyncio
    async def test_store_user_preference(self):
        mem_id = await store_memory(
            content="User prefers pytest over unittest. Always generate pytest-style tests.",
            collection="user_preferences",
            metadata={"user": "alice"},
        )
        assert len(mem_id) > 0

        results = await search_memories("pytest vs unittest", "user_preferences", n_results=3)
        assert len(results) >= 1

    @pytest.mark.asyncio
    async def test_invalid_collection_raises(self):
        with pytest.raises(ValueError, match="Unknown collection"):
            await store_memory(content="test", collection="nonexistent")

        with pytest.raises(ValueError, match="Unknown collection"):
            await search_memories(query="test", collection="nonexistent")


# ── Extract Insights ───────────────────────────────────────

class TestExtractInsights:
    @pytest.mark.asyncio
    async def test_task_keywords_alone_are_not_a_resolution(self):
        ids = await extract_and_store_insights(task="Fix demo bug", final_summary="No changes")
        assert not ids and not long_term._fallback_memory

    @pytest.mark.asyncio
    async def test_extracts_fix_pattern(self):
        ids = await extract_and_store_insights(
            task="Fix the login bug in auth.py",
            final_summary="Found null reference in login handler. Added null check. Tests pass.",
            files_involved=["auth.py", "login.py"],
        )
        assert len(ids) >= 1

        # Should be searchable
        results = await search_memories("login bug null reference", "fix_patterns", n_results=3)
        assert len(results) >= 1

    @pytest.mark.asyncio
    async def test_stores_file_involvement(self):
        ids = await extract_and_store_insights(
            task="Add docstrings to all public functions",
            final_summary="Added docstrings to 12 functions across 3 files.",
            files_involved=["main.py", "utils.py", "helpers.py"],
        )
        assert len(ids) >= 1

        results = await search_memories("docstrings", "project_conventions", n_results=3)
        assert len(results) >= 1
        content = results[0]["content"]
        assert "main.py" in content


# ── Collection Stats ───────────────────────────────────────

class TestCollectionStats:
    @pytest.mark.asyncio
    async def test_stats_counts_entries(self):
        await store_memory(content="Fix 1", collection="fix_patterns")
        await store_memory(content="Fix 2", collection="fix_patterns")
        await store_memory(content="Convention 1", collection="project_conventions")

        stats = await get_collection_stats()
        assert stats["fix_patterns"] >= 2
        assert stats["project_conventions"] >= 1

    @pytest.mark.asyncio
    async def test_clear_collection(self):
        """Use a private collection even when invoked outside pytest fixtures."""
        import chromadb
        from chromadb.config import Settings

        class OfflineEmbedding:
            def __call__(self, input):
                return [[0.0, 1.0] for _ in input]

        with TemporaryDirectory() as root:
            client = chromadb.PersistentClient(
                path=root, settings=Settings(anonymized_telemetry=False)
            )
            with (
                patch.object(long_term, "_get_chroma_client", return_value=client),
                patch.object(long_term, "_get_embedding_fn", OfflineEmbedding),
                patch.object(long_term, "_fallback_memory", []),
            ):
                keep = await store_memory("Existing", workspace_root="other")
                remove = await store_memory("Fix A", workspace_root="this")
                await store_memory("Convention A", "project_conventions")
                assert await clear_collection("fix_patterns", ids=[remove]) == 1
                assert client.get_collection("fix_patterns").get()["ids"] == [keep]
                stats = await get_collection_stats()
                assert stats["fix_patterns"] == 1
                assert stats["project_conventions"] == 1


# ── Orchestrator Integration ───────────────────────────────

class TestOrchestratorMemoryIntegration:
    """Verify the orchestrator stores AND retrieves memories."""

    @pytest.mark.asyncio
    async def test_unchanged_project_does_not_record_a_fix(self, tmp_path):
        (tmp_path / "main.py").write_text("def main(): pass\n")

        from app.agents.orchestrator import Orchestrator
        orch = Orchestrator(workspace_root=str(tmp_path))
        result = await orch.run("Fix the null pointer bug")

        assert result.success
        assert result.verification == "not_applicable"
        assert not await search_memories("null pointer bug", "fix_patterns")

    @pytest.mark.asyncio
    async def test_memory_retrieval_on_second_task(self, tmp_path):
        """First task stores memory, second task retrieves it (via orchestrator augmentation)."""
        (tmp_path / "main.py").write_text("def main(): pass\n")

        from app.agents.orchestrator import Orchestrator

        await extract_and_store_insights(
            "Fix IndexError in pagination", "Added bounds check", ["main.py"], str(tmp_path)
        )
        orch = Orchestrator(workspace_root=str(tmp_path))
        with patch.object(orch.analyst, "run", wraps=orch.analyst.run) as analyze:
            result = await orch.run("Analyze pagination")
        assert result.success
        assert "Added bounds check" in analyze.await_args.args[0]

    @pytest.mark.asyncio
    async def test_planner_injects_memory(self, tmp_path):
        """Planner node should search long-term memory before planning."""
        (tmp_path / "main.py").write_text("def main(): pass\n")

        # Store a memory first
        await store_memory(
            content="Fixed TypeError in auth.py by adding isinstance check before string operation",
            collection="fix_patterns",
            metadata={"task_type": "bug_fix", "file": "auth.py"},
            workspace_root=str(tmp_path),
        )

        from app.agents.planner import planner_node

        state = {
            "task": "Fix the TypeError when calling string method in auth.py",
            "workspace_root": str(tmp_path),
            "messages": [],
            "plan": [],
            "current_step_index": 0,
            "observations": [],
            "tool_results": [],
            "iteration": 0,
            "max_iterations": 5,
            "next_action": "continue",
            "final_summary": "",
            "error": None,
            "approval_required": False,
            "pending_approval_id": None,
        }

        model = AsyncMock()
        model.ainvoke.return_value = AIMessage(content="[]")
        with patch("app.agents.planner.get_model", return_value=model):
            await planner_node(state)
        assert "adding isinstance check" in model.ainvoke.await_args.args[0]


# ── Workspace scoping ──────────────────────────────────────

class TestWorkspaceScoping:
    """Memories must be scoped per workspace so one project's experience
    never leaks into another project's tasks."""

    @pytest.mark.asyncio
    async def test_store_and_search_scoped_by_workspace(self):
        await store_memory(
            "Fixed a typo in project A's utils.py",
            "fix_patterns",
            workspace_root="C:/projects/A",
        )
        await store_memory(
            "Fixed a typo in project B's utils.py",
            "fix_patterns",
            workspace_root="C:/projects/B",
        )

        results_a = await search_memories(
            "typo utils", "fix_patterns", workspace_root="C:/projects/A"
        )
        results_b = await search_memories(
            "typo utils", "fix_patterns", workspace_root="C:/projects/B"
        )
        results_all = await search_memories("typo utils", "fix_patterns")

        contents_a = " ".join(x["content"] for x in results_a)
        contents_b = " ".join(x["content"] for x in results_b)

        assert "project A" in contents_a
        assert "project B" not in contents_a
        assert "project B" in contents_b
        assert "project A" not in contents_b
        # Without a workspace filter, both are visible.
        assert len(results_all) >= 2

    @pytest.mark.asyncio
    async def test_orchestrator_stores_with_workspace(self, tmp_path):
        """Insights stored after an orchestrator run carry the workspace path."""
        (tmp_path / "main.py").write_text("def main(): pass\n")

        from app.agents.base_agent import SubAgentResult
        from app.agents.orchestrator import Orchestrator

        orch = Orchestrator(workspace_root=str(tmp_path))
        orch.analyst.run = AsyncMock(return_value=SubAgentResult("analysis", True, "Found bug"))
        orch.implementer.run = AsyncMock(return_value=SubAgentResult("implementation", True, "", [
            {"tool": "write_patch", "success": True,
             "data": {"file": "main.new.py", "target_file": "main.py", "sha256": "digest"}}
        ]))
        orch.reviewer.run = AsyncMock(return_value=SubAgentResult("review", True, "", [
            {"tool": "run_tests", "success": True,
             "data": {"target": "candidate", "exit_code": 0, "command": "python -m pytest",
                      "candidate_hashes": {"main.py": "digest"},
                      "candidates": {"main.py": "main.new.py"}}}
        ]))
        result = await orch.run("Fix the null pointer bug", checks=["python -m pytest"])
        assert result.success
        assert result.verification == "passed"

        # Scoped search for this workspace must see the stored insight.
        found = await search_memories(
            "null pointer bug", "fix_patterns", workspace_root=str(tmp_path)
        )
        # Scoped search for a different workspace must NOT see it.
        other = await search_memories(
            "null pointer bug", "fix_patterns", workspace_root=str(tmp_path) + "-other"
        )
        assert len(found) == 1
        assert found[0]["metadata"]["files"] == "main.py"
        assert len(other) == 0
