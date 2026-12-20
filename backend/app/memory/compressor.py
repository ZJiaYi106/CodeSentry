"""Bound model context without separating tool requests from their responses."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage

from app.config import get_settings

logger = logging.getLogger("codesentry.compressor")
_CHARS_PER_TOKEN = 4


def _size(message: BaseMessage) -> int:
    size = len(str(message.content))
    # OpenAI tool arguments live outside content and can contain a full source file.
    if isinstance(message, AIMessage) and message.tool_calls:
        size += len(str(message.tool_calls))
    return size


def estimate_tokens(messages: list[BaseMessage]) -> int:
    """Approximate text and structured call sizes, rounded up."""
    chars = sum(_size(message) for message in messages)
    return (chars + _CHARS_PER_TOKEN - 1) // _CHARS_PER_TOKEN


def _clip(text: str, limit: int) -> str:
    """Keep the start and end, including errors at the tail of a tool response."""
    if len(text) <= limit:
        return text
    marker = " …[truncated]… "
    if limit < len(marker) + 4:
        return text[:limit]
    tail = (limit - len(marker)) // 3
    return text[:limit - len(marker) - tail] + marker + text[-tail:]


def _is_call(message: BaseMessage) -> bool:
    return isinstance(message, AIMessage) and bool(message.tool_calls)


def _fit_text(messages: list[BaseMessage], budget: int) -> list[BaseMessage]:
    """Leave tool calls intact and share remaining space among variable-size messages."""
    result = messages.copy()
    budget -= sum(_size(msg) for msg in messages if _is_call(msg))
    editable = [i for i, msg in enumerate(messages) if not _is_call(msg)]
    # Fit short messages first so the newest instructions typically remain verbatim.
    for position, index in enumerate(sorted(editable, key=lambda i: _size(messages[i]))):
        msg = messages[index]
        allowance = budget // (len(editable) - position)
        if _size(msg) > allowance:
            result[index] = msg.model_copy(update={"content": _clip(str(msg.content), allowance)})
        budget -= _size(result[index])
    return result


async def _summarize(messages: list[BaseMessage], model: Any, limit: int) -> HumanMessage:
    lines = []
    for msg in messages:
        text = str(msg.content)
        if _is_call(msg):
            text = f"Tools: {', '.join(call['name'] for call in msg.tool_calls)}. {text}"
        lines.append(f"[{msg.type}] {_clip(text, 250)}")
    summary = _clip("\n".join(lines), 4000)
    marker = "[CONTEXT COMPRESSED] "
    if limit <= len(marker):
        return HumanMessage(content=_clip(summary, limit))
    if model is not None:
        try:
            prompt = HumanMessage(content="Summarize the task, actions and results.\n" + summary)
            async with asyncio.timeout(15):
                response = await model.ainvoke([prompt])
            summary = str(response.content)
        except Exception as exc:
            logger.warning("Context summary unavailable, retaining excerpts: %s", type(exc).__name__)
    return HumanMessage(content=marker + _clip(summary, limit - len(marker)))


async def compress_if_needed(
    messages: list[BaseMessage],
    model: Any,
    threshold_tokens: int | None = None,
) -> list[BaseMessage]:
    """Preserve system messages and the most recent complete tool exchanges.

    A system prompt is never cut, even if its size alone exceeds the threshold.
    Pass model=None to compress deterministically without an extra model call.
    """
    if threshold_tokens is None:
        threshold_tokens = get_settings().context_compression_threshold_tokens
    if estimate_tokens(messages) <= threshold_tokens:
        return messages

    system = [m for m in messages if isinstance(m, SystemMessage)]
    history = [m for m in messages if not isinstance(m, SystemMessage)]
    # Leave room for a compact user message even if the system alone fills the window.
    budget = threshold_tokens * _CHARS_PER_TOKEN - sum(_size(m) for m in system)
    if budget <= 0:
        budget = 64
    header_size = min(budget, 2000, max(32, budget // 4))

    start = max(0, len(history) - 6)
    while start and isinstance(history[start], ToolMessage):
        start -= 1
    # Summarize whole exchanges if the call arguments themselves cannot fit.
    # Partial tool arguments or orphaned responses are invalid for chat APIs.
    while start < len(history):
        minimum = sum(
            _size(m) if _is_call(m) else min(16, _size(m)) for m in history[start:]
        )
        if minimum <= budget - (header_size if start else 0):
            break
        start += 1
        while start < len(history) and isinstance(history[start], ToolMessage):
            start += 1

    result = system
    if start:
        if start == len(history):
            header_size = min(budget, 2000)
        summary = await _summarize(history[:start], model, header_size)
        result.append(summary)
        budget -= _size(summary)
    result.extend(_fit_text(history[start:], budget))
    return result
