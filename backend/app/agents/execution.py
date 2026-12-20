"""Tool execution and candidate verification shared by both agent workflows."""

from __future__ import annotations

import json
import logging
from typing import Any

from app.audit.logger import log_event
from app.security.approval_gate import EmitFn, _BaseGate
from app.security.permissions import RiskLevel, get_tool_risk, needs_approval
from app.tools.base import ToolResult
from app.tools.registry import ToolRegistry

logger = logging.getLogger(__name__)


async def execute_tool(
    registry: ToolRegistry,
    name: str,
    args: dict[str, Any],
    *,
    agent: str,
    gate: _BaseGate,
    threshold: RiskLevel,
    emit: EmitFn | None,
) -> ToolResult:
    """Publish a result exactly once, including denials and tool failures."""
    risk = RiskLevel.LOW
    try:
        risk = get_tool_risk(name)
        tool = registry.get(name)
        decision = None
        if needs_approval(name, threshold):
            decision = await gate.request(name, args, agent, risk)
        if decision is not None and not decision.approved:
            result = ToolResult(name, False, error=f"Approval denied: {decision.reason}")
        else:
            result = await tool.run(**args)
    except Exception as exc:
        result = ToolResult(name, False, error=str(exc))

    result.risk_level = risk
    record = {"agent": agent, **result.to_dict()}
    data = result.data if isinstance(result.data, dict) else {}
    # Retain the target and verification evidence without logging source contents.
    metadata = {k: data[k] for k in ("file", "target_file", "sha256", "target", "exit_code",
                                      "candidate_hashes", "match_count", "count") if k in data}
    log_event(
        event_type="tool_call", agent=agent, tool_name=name, risk_level=risk.value,
        parameters={k: args[k] for k in ("file_path", "path", "command") if k in args},
        output_summary=result.error or json.dumps(metadata, ensure_ascii=False),
        duration_ms=result.duration_ms, success=result.success,
    )
    if emit:
        try:
            emit("tool_call", record)
        except Exception:
            logger.warning("Could not publish tool result", exc_info=True)
    return result


def candidate_verdict(calls: list[dict[str, Any]]) -> tuple[str, dict[str, dict[str, Any]]]:
    """A test of a baseline, stale draft or different snapshot cannot verify a change."""
    latest = {}
    verdict = "not_applicable"
    for call in calls:
        data = call.get("data") or {}
        if call["tool"] == "write_patch" and call["success"]:
            target = data.get("target_file") or data.get("original_file") or data["file"]
            latest[target] = data
            verdict = "unverified"
        elif call["tool"] == "run_tests" and latest:
            hashes = data.get("candidate_hashes") or {}
            if data.get("target") != "candidate" or not all(
                info.get("sha256") and hashes.get(path) == info["sha256"]
                and (data.get("candidates") or {}).get(path) == info["file"]
                for path, info in latest.items()
            ):
                verdict = "unverified"
            elif data.get("blocked") or data.get("exit_code") is None:
                verdict = "blocked"
            else:
                verdict = "passed" if call["success"] and data.get("exit_code") == 0 else "failed"
    return verdict, latest


def verification_summary(verdict: str, changes: dict[str, dict[str, Any]]) -> str:
    if not changes:
        return ""
    status = {
        "passed": "候选版本测试通过",
        "failed": "候选版本测试失败",
        "blocked": "测试环境受阻，候选版本尚未验证",
        "unverified": "候选版本尚未验证，缺少同版本的通过记录",
    }[verdict]
    lines = [f"**{status}**"]
    for target, data in changes.items():
        digest = data.get("sha256", "")[:12]
        lines.append(f"- `{target}` → `{data['file']}`（{digest or '无版本摘要'}）")
    return "\n".join(lines)
