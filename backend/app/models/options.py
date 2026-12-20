"""Wire options shared by agent calls and the workbench's streaming diagnostic."""

from __future__ import annotations

import re
from typing import Any

from app.config import ModelProvider, Settings


def anthropic_root(base_url: str) -> str:
    # The Anthropic SDK appends /v1/messages itself.
    return base_url.rstrip("/").removesuffix("/v1")


def reasoning_options(settings: Settings) -> dict[str, Any]:
    effort = settings.reasoning_effort
    if effort == "auto":
        return {}
    if settings.model_provider != ModelProvider.ANTHROPIC:
        return {"reasoning_effort": effort}
    model = settings.model_name.lower()
    # Earlier Claude models use a token budget instead of adaptive effort.
    if re.search(r"claude-(3-7-sonnet|(?:sonnet|haiku|opus)-4(?:[-.](?:0|1|5))?)(?:$|-\d{8}$)", model):
        budget = {"low": 1024, "medium": 2048, "high": 4096}[effort]
        return {"thinking": {"type": "enabled", "budget_tokens": budget}}
    return {"thinking": {"type": "adaptive"}, "output_config": {"effort": effort}}


def reasoning_model(settings: Settings) -> bool:
    name = settings.model_name.lower().split("/")[-1]
    return settings.reasoning_effort != "auto" or bool(
        re.match(r"^(?:o[1-9]|gpt-[5-9])(?:[-.]|$)", name)
    )


def text_content(content: Any) -> str:
    """Keep only user-visible text from multipart messages, excluding thinking/tool blocks."""
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = []
    for block in content:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict) and block.get("type", "text") in ("text", "output_text"):
            if isinstance(block.get("text"), str):
                parts.append(block["text"])
    return "".join(parts)
