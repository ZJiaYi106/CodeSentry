"""Goal-level regressions. Only deterministic model decisions are stubbed."""
from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage, ToolMessage

from app.agents import graph, planner
from app.agents.orchestrator import TaskIntent, classify_task_intent
from app.config import account_id
from app.memory import long_term
from app.models import provider
from app.tools.registry import ToolRegistry

TASK = "修复 calc.py 的 add，使 add(2, 1) 返回 3 并验证"
ORIGINAL = "def add(a, b):\n    return a - b\n"
WRONG = ORIGINAL.replace("-", "*")
GOOD = ORIGINAL.replace("-", "+")
FULL = "python -m pytest -q"


@pytest.fixture
def project(tmp_path):
    (tmp_path / "calc.py").write_text(ORIGINAL)
    (tmp_path / "test_calc.py").write_text(
        "from calc import add\ndef test_add():\n    assert add(2, 1) == 3\n"
    )
    (tmp_path / "test_other.py").write_text("def test_other():\n    assert len('hi') == 2\n")
    return tmp_path


def call(name, **args):
    return AIMessage(content="", tool_calls=[{"name": name, "id": "call", "args": args}])


class Model:
    def __init__(self, *, mode="repair"):
        self.mode = mode
        self.writes = 0
        self.inputs = []
        self.counts = {}

    def bind_tools(self, tools):
        names = {t["function"]["name"] for t in tools}
        self.role = ("implement" if "write_patch" in names else
                     "review" if "run_tests" in names else "analyze")
        return self

    async def ainvoke(self, messages):
        n = self.counts[self.role] = self.counts.get(self.role, 0) + 1
        if self.mode == "long" and self.role != "review":
            if n < 6 or (n == 6 and self.role == "analyze"):
                return call("read_file", file_path="calc.py")
            if n == 6:
                return call("write_patch", file_path="calc.py", content=GOOD)
            return AIMessage(content="ok")
        if self.role == "analyze":
            return AIMessage(content="定位到 calc.py。")
        if any(isinstance(m, ToolMessage) for m in messages):
            return AIMessage(content="已处理。")
        if self.mode == "no_write":
            return AIMessage(content="已修复并测试。")
        if self.role == "implement":
            self.inputs.append(messages[-1].content)
            self.writes += 1
            if self.mode == "unrelated" or (self.mode == "repair" and self.writes == 1):
                return call("write_patch", file_path="calc.py", content=WRONG)
            if self.mode == "repair":
                return call("write_patch", file_path="calc.py", old_text="a * b", content="a + b")
            return call("write_patch", file_path="calc.py", content=GOOD)
        return call("run_tests", command=FULL + " test_other.py" if self.mode == "unrelated" else FULL)


@pytest.mark.parametrize("mode", ["repair", "unrelated", "no_write", "blocked", "long"])
async def test_goal_completion(project, monkeypatch, test_settings, mode):
    model = Model(mode=mode)
    monkeypatch.setattr(provider, "get_model", lambda: model)
    memory = AsyncMock()
    monkeypatch.setattr(long_term, "extract_and_store_insights", memory)
    events = []
    test_settings.account_test_image = ""
    token = account_id.set("test" if mode == "blocked" else "")
    try:
        result = await graph.run_orchestrator_agent(
            TASK, str(project), emit=lambda k, v: events.append((k, v)),
        )
    finally:
        account_id.reset(token)
    tests = [c["data"] for c in result["tool_results"] if c["tool"] == "run_tests"]
    assert (project / "calc.py").read_text() == ORIGINAL
    assert [d for k, d in events if k == "tool_call"] == result["tool_results"]
    if mode == "repair":
        assert [t["exit_code"] for t in tests] == [1, 0]
        assert "test_add" in model.inputs[1] and "calc.new.py" in model.inputs[1]
        assert (project / "calc.new-2.py").read_text() == GOOD
        assert result["verification"] == "passed" and result["success"]
        assert len(result["approvals"]) == 4
        assert result["goal"]["attempts"] == 2
        assert result["error"] is None and memory.await_count == 1
    elif mode == "long":
        assert result["success"] and result["verification"] == "passed"
        assert result["iteration"] <= 15
    else:
        assert not result["success"] and not memory.await_count
        if mode == "unrelated":
            assert [t["exit_code"] for t in tests] == [0, 1]
            assert result["verification"] == "failed"
        if mode == "no_write":
            assert not result["tool_results"] and "未生成" in result["error"]
        if mode == "blocked":
            assert result["verification"] == "blocked" and model.writes == 1
            assert "ACCOUNT_TEST_IMAGE" in result["error"] and "exit_code" not in tests[0]


async def test_single_replans_from_real_failure(project, monkeypatch):
    attempts = []

    class Plan:
        async def ainvoke(self, prompt):
            attempts.append(prompt)
            return AIMessage(content=json.dumps([
                {"tool_name": "write_patch", "tool_args": {
                    "file_path": "calc.py", "content": WRONG if len(attempts) == 1 else GOOD,
                }},
                {"tool_name": "run_tests", "tool_args": {"command": FULL}},
            ]))

    monkeypatch.setattr(planner, "get_model", Plan)
    result = await graph.run_agent(TASK, str(project))
    assert len(attempts) == 2 and "test_add" in attempts[1]
    assert result["success"] and not result["error"]
    assert result["outcome"] == "success" and result["verification"] == "passed"


@pytest.mark.parametrize("task", ["只解释如何修复，不要修改文件", "请审查代码", "如何修复它", "what is address?", "do not change this"])
def test_read_only_intent(task):
    assert classify_task_intent(task) == TaskIntent.ANALYSIS


async def test_partial_edit_requires_exact_match(project):
    registry = ToolRegistry(str(project))
    tool = registry.get("write_patch")
    for text in ["", "missing", "a"]:
        result = await tool.run(file_path="calc.py", old_text=text, content="X")
        assert not result.success and not registry.candidates
    assert (project / "calc.py").read_text() == ORIGINAL


async def test_extra_check_cannot_be_skipped(project, monkeypatch):
    monkeypatch.setattr(provider, "get_model", lambda: Model(mode="good"))
    extra = FULL + " test_calc.py::test_add"
    result = await graph.run_orchestrator_agent(TASK, str(project), checks=[extra])
    assert result["success"] and result["goal"]["missing"] == []
    tests = [c["data"]["command"] for c in result["tool_results"] if c["tool"] == "run_tests"]
    assert tests == [FULL, extra]


async def test_parallel_file_exploration_is_read_only(project, monkeypatch, test_settings):
    import asyncio
    pending = 0
    both = asyncio.Event()
    events = []
    test_settings.model_api_key = "fake-key"

    class Reader:
        def bind_tools(self, tools):
            assert {t["function"]["name"] for t in tools}.isdisjoint({"write_patch", "run_tests"})
            return self

        async def ainvoke(self, messages):
            nonlocal pending
            prompt = messages[1].content
            if prompt.startswith("使用 read_file"):
                if len(messages) > 2:
                    return AIMessage(content="文件包含 add")
                pending += 1
                if pending == 2:
                    both.set()
                await asyncio.wait_for(both.wait(), 2)
                return call("read_file", file_path=prompt.split("@")[1].split("。")[0])
            assert "并行探索记录" in prompt
            return AIMessage(content="add 被 test_add 调用。")

    monkeypatch.setattr(provider, "get_model", Reader)
    result = await graph.run_orchestrator_agent(
        "请分析 @calc.py 和 @test_calc.py", str(project), emit=lambda k, v: events.append((k, v)),
    )
    assert result["final_summary"] == "add 被 test_add 调用。"
    assert result["iteration"] == 5 and len(result["tool_results"]) == 2
    assert all(c["tool"] == "read_file" for c in result["tool_results"])
    assert not result["approvals"]


async def test_no_change_is_not_a_patch(project):
    tool = ToolRegistry(str(project)).get("write_patch")
    answer = await tool.run(file_path="calc.py", content=ORIGINAL)
    assert not answer.success and not (project / "calc.new.py").exists()


async def test_changed_draft_is_not_restored(project):
    old = {"tool": "write_patch", "success": True, "data": {
        "target_file": "calc.py", "file": "calc.new.py", "sha256": "different"
    }}
    (project / "calc.new.py").write_text(WRONG)
    with pytest.raises(ValueError, match="已变化"):
        await graph.run_orchestrator_agent(TASK, str(project), resume=[old])


async def test_goal_can_require_more_work_even_when_tests_are_green(project, monkeypatch):
    class ReviewerAsksForMore(Model):
        async def ainvoke(self, messages):
            if self.role == "review" and any(isinstance(m, ToolMessage) for m in messages):
                return AIMessage(content="REVISE 缺少用户要求的参数说明")
            return await super().ainvoke(messages)

    model = ReviewerAsksForMore(mode="good")
    monkeypatch.setattr(provider, "get_model", lambda: model)
    result = await graph.run_orchestrator_agent(TASK, str(project))
    assert not result["success"] and result["verification"] == "unverified"
    assert model.writes == 2 and "缺少用户要求的参数说明" in model.inputs[-1]


async def test_no_budget_for_wrapup_does_not_lose_a_passing_result(project, monkeypatch):
    model = Model(mode="long")
    monkeypatch.setattr(provider, "get_model", lambda: model)
    result = await graph.run_orchestrator_agent(TASK, str(project), max_iterations=14)
    assert result["success"] and result["verification"] == "passed"
    assert result["goal"]["remaining"] == 0


async def test_compiled_graph_also_uses_shared_checks(project, monkeypatch):
    class Plan:
        async def ainvoke(self, prompt):
            return AIMessage(content=json.dumps([{"tool_name": "write_patch", "tool_args": {
                "file_path": "calc.py", "content": GOOD,
            }}]))

    monkeypatch.setattr(planner, "get_model", Plan)
    result = await graph.build_agent_graph().ainvoke({"task": TASK, "workspace_root": str(project)})
    assert result["verification"] == "passed"
    assert result["goal"]["required"] == [FULL] and result["tool_results"][-1]["tool"] == "run_tests"
