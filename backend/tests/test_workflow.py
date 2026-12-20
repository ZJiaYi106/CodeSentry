"""Exercise the real candidate, approval, test, and reporting chain without an LLM."""

from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage, ToolMessage

from app.agents.execution import candidate_verdict
from app.agents.orchestrator import Orchestrator
from app.memory import long_term
from app.models import provider


class ScriptedModel:
    """Send deterministic model responses while all requested tools run normally."""

    def __init__(self, *, interrupt=False, skip_tests=False):
        self.interrupt = interrupt
        self.skip_tests = skip_tests
        self.calls = 0

    def bind_tools(self, tools):
        self.names = {tool["function"]["name"] for tool in tools}
        return self

    async def ainvoke(self, messages):
        self.calls += 1
        if any(isinstance(m, ToolMessage) for m in messages):
            if self.interrupt and "write_patch" in self.names:
                raise RuntimeError("model disconnected after write")
            return AIMessage(content="Recorded the tool results.")
        if "write_patch" in self.names:
            return AIMessage(content="", tool_calls=[{
                "id": "write", "name": "write_patch",
                "args": {"file_path": "calc.py", "content": "n = 2\n"},
            }])
        if "run_tests" in self.names:
            assert "calc.py → calc.new.py" in messages[-1].content
            tools = [{"id": "diff", "name": "git_diff", "args": {}}]
            if not self.skip_tests:
                tools.append({"id": "test", "name": "run_tests",
                              "args": {"command": "python -m pytest -q"}})
            return AIMessage(content="", tool_calls=tools)
        return AIMessage(content="Check calc.py.")


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    (tmp_path / "calc.py").write_text("n = 1\n")
    store = AsyncMock()
    monkeypatch.setattr(long_term, "extract_and_store_insights", store)
    return tmp_path, store


@pytest.mark.parametrize("expected,passed", [(1, False), (2, True)])
async def test_only_the_tested_candidate_can_be_a_success(workspace, monkeypatch, expected, passed):
    root, store = workspace
    (root / "test_calc.py").write_text(
        f"from calc import n\ndef test_value():\n    assert n == {expected}\n"
    )
    monkeypatch.setattr(provider, "get_model", ScriptedModel)
    events = []
    result = await Orchestrator(str(root), emit=lambda k, v: events.append((k, v))).run(
        "Fix calc.py"
    )

    assert result.success is passed
    assert result.outcome == ("success" if passed else "partial")
    assert result.verification == ("passed" if passed else "failed")
    assert result.reviewer_result.success is passed
    assert ("候选版本测试通过" if passed else "候选版本测试失败") in result.final_summary
    assert "calc.new.py" in result.final_summary
    assert [c for k, c in events if k == "tool_call"] == result.tool_results
    write, diff, test = result.tool_results
    assert [c["tool"] for c in result.tool_results] == ["write_patch", "git_diff", "run_tests"]
    assert not diff["data"]["empty"]
    assert test["data"]["target"] == "candidate"
    assert test["data"]["candidate_hashes"] == {"calc.py": write["data"]["sha256"]}
    assert test["data"]["exit_code"] == (0 if passed else 1)
    assert [a.tool_name for a in result.approvals] == ["write_patch", "run_tests"]
    assert (root / "calc.py").read_text() == "n = 1\n"
    assert (root / "calc.new.py").read_text() == "n = 2\n"
    if passed:
        store.assert_awaited_once_with(
            task="Fix calc.py", final_summary=result.final_summary,
            files_involved=["calc.py"], workspace_root=str(root),
        )
    else:
        store.assert_not_awaited()


@pytest.mark.parametrize("interrupt", [False, True])
async def test_unverified_or_interrupted_draft_is_retained(workspace, monkeypatch, interrupt):
    root, store = workspace
    model = ScriptedModel(interrupt=interrupt, skip_tests=True)
    monkeypatch.setattr(provider, "get_model", lambda: model)
    result = await Orchestrator(str(root)).run("Fix calc.py")
    assert not result.success and result.outcome == "partial"
    assert result.verification == "unverified"
    assert "尚未验证" in result.final_summary
    assert (root / "calc.new.py").read_text() == "n = 2\n"
    assert result.tool_results[0]["data"]["file"] == "calc.new.py"
    if interrupt:
        assert result.error == "model disconnected after write"
        assert result.reviewer_result is None
        assert len(result.tool_results) == 1
    store.assert_not_awaited()


async def test_global_budget_includes_all_phases(workspace, monkeypatch):
    root, store = workspace
    model = ScriptedModel()
    monkeypatch.setattr(provider, "get_model", lambda: model)
    result = await Orchestrator(str(root), max_iterations=1).run("Fix calc.py")
    assert model.calls == 1
    assert not result.success and "上限" in result.error
    assert not result.tool_results and not (root / "calc.new.py").exists()
    store.assert_not_awaited()


def test_evidence_must_match_latest_draft_and_hash():
    write = {"tool": "write_patch", "success": True,
             "data": {"file": "a.new.py", "target_file": "a.py", "sha256": "first"}}
    test = {"tool": "run_tests", "success": True,
            "data": {"target": "candidate", "exit_code": 0,
                     "candidates": {"a.py": "a.new.py"}, "candidate_hashes": {"a.py": "first"}}}
    assert candidate_verdict([write, test])[0] == "passed"
    for change in ({"file": "a.new-2.py"}, {"sha256": "second"}):
        newer = {**write, "data": {**write["data"], **change}}
        assert candidate_verdict([write, test, newer])[0] == "unverified"
        assert candidate_verdict([write, test, newer, test])[0] == "unverified"
    baseline = {**test, "data": {"target": "workspace", "exit_code": 0}}
    assert candidate_verdict([write, baseline])[0] == "unverified"
