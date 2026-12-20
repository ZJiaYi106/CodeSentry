"""Discover a provider's catalog and measure one bounded, user-initiated completion.

No workspace data, answer text or upstream error bodies leave this module. An HTTP
success alone is not evidence that the model can generate a visible reply.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass
from typing import AsyncIterator

import httpx
from fastapi import HTTPException

from app.config import ModelProvider, Settings
from app.models.options import reasoning_model, reasoning_options, text_content
from app.models.transport import async_client, connection

MAX_MODELS = 1000
MAX_CATALOG_BYTES = 6 * 1024 * 1024
MAX_REPLY_BYTES = 512 * 1024
PROMPT = "Print the integers 1 through 30, separated by spaces. No explanation or formatting."
_NON_CHAT = re.compile(
    r"(?:^|[/_.-])(?:embeddings?|embed|rerank(?:er)?|whisper|tts|dall-e|moderation|"
    r"image(?:gen)?|transcribe|realtime|speech|audio|sora)(?:[-._/]|$)", re.I,
)


def _check_status(response: httpx.Response, listing: bool = False):
    status = response.status_code
    if 200 <= status < 300:
        return
    if status in (401, 403):
        detail = "服务商拒绝访问，请检查 API Key 和模型权限"
    elif status == 429:
        detail = "服务商限流或额度不足，请稍后再试"
    elif 300 <= status < 400:
        detail = "模型接口返回重定向，请直接填写最终接口地址"
    elif listing and status in (400, 404, 405, 501):
        detail = "接口不支持列出模型，或地址不正确。可以手动填写模型 ID"
    elif status == 404:
        detail = "找不到模型或对话接口，请检查模型 ID 和接口地址"
    elif status in (400, 422):
        detail = "模型拒绝请求参数，请检查协议、流式输出支持，或将思考强度改为自动"
    else:
        detail = f"服务商响应异常（HTTP {status}）"
    # Provider authorization failures must not log the user out of CodeSentry.
    raise HTTPException(502, detail)


async def _read_json(response: httpx.Response, limit: int):
    buf = bytearray()
    async for chunk in response.aiter_bytes():
        if len(buf) + len(chunk) > limit:
            raise HTTPException(502, "模型接口返回的数据过大")
        buf.extend(chunk)
    return json.loads(buf)


def _model_id(item, key: str) -> str | None:
    if isinstance(item, dict):
        output = item.get("architecture")
        if isinstance(output, dict):
            modalities = output.get("output_modalities")
            if isinstance(modalities, list) and modalities and "text" not in modalities:
                return None
        item = item.get("id") or item.get("name")
    if not isinstance(item, str):
        return None
    mid = item.strip()
    if (not mid or len(mid) > 160 or not mid.isprintable() or _NON_CHAT.search(mid)
            or (key and (mid == key or (len(key) >= 8 and key in mid)))):
        return None
    return mid


async def discover(settings: Settings) -> dict:
    base, headers = connection(settings)
    start = time.monotonic()
    ids: dict[str, None] = {}
    cursors: set[str] = set()
    params = {"limit": 100} if settings.model_provider == ModelProvider.ANTHROPIC else {}
    filtered = 0
    truncated = False
    async with asyncio.timeout(15), async_client(settings, timeout=12) as client:
        for _ in range(10):
            async with client.stream("GET", base + "/models", headers=headers, params=params) as response:
                _check_status(response, listing=True)
                payload = await _read_json(response, MAX_CATALOG_BYTES)
            items = payload.get("data", payload.get("models")) if isinstance(payload, dict) else payload
            if not isinstance(items, list):
                raise HTTPException(502, "服务商未返回模型列表，可以手动填写模型 ID")
            for item in items:
                mid = _model_id(item, settings.model_api_key)
                if not mid:
                    filtered += 1
                elif len(ids) < MAX_MODELS:
                    ids[mid] = None
                else:
                    truncated = True
                    break
            if truncated or not isinstance(payload, dict) or not payload.get("has_more"):
                break
            cursor = payload.get("last_id")
            # Never follow provider-supplied URLs or forward credentials to another origin.
            if (len(ids) >= MAX_MODELS or not isinstance(cursor, str) or not cursor
                    or cursor in cursors or len(cursor) > 256 or not cursor.isprintable()
                    or (settings.model_api_key and settings.model_api_key in cursor)):
                truncated = True
                break
            cursors.add(cursor)
            params["after_id"] = cursor
        else:
            truncated = True
    return {
        "models": list(ids), "filtered": filtered, "truncated": truncated,
        "latency_ms": round((time.monotonic() - start) * 1000),
    }


async def _events(response: httpx.Response) -> AsyncIterator[dict | None]:
    """Parse UTF-8 SSE frames even when split mid-line or mid-codepoint."""
    size = 0
    buf = bytearray()
    data = []
    async for chunk in response.aiter_bytes():
        size += len(chunk)
        if size > MAX_REPLY_BYTES:
            raise HTTPException(502, "测速响应超过大小限制")
        buf.extend(chunk)
        while (end := buf.find(b"\n")) >= 0:
            line = bytes(buf[:end]).rstrip(b"\r")
            del buf[:end + 1]
            if line.startswith(b"data:"):
                data.append(line[5:].lstrip())
            elif not line and data:
                value = b"\n".join(data).strip()
                data.clear()
                if value == b"[DONE]":
                    yield None
                    return
                if value:
                    yield json.loads(value)
    if buf or data:
        raise HTTPException(502, "测速响应不完整，请重试")


@dataclass
class Sample:
    first: float | None = None
    last: float | None = None
    visible: str = ""
    usage: int | None = None
    thinking: bool = False
    done: bool = False
    in_thought: bool = False
    pending_tag: str = ""

    def read(self, frame: dict, now: float, anthropic: bool):
        if not isinstance(frame, dict) or frame.get("error") or frame.get("type") == "error":
            raise HTTPException(502, "服务商中断了输出，请检查模型权限、额度和参数")
        usage = frame.get("usage") or {}
        if anthropic:
            kind = frame.get("type")
            delta = frame.get("delta") or {}
            block = frame.get("content_block") or {}
            if delta.get("type") == "thinking_delta" or block.get("type") in ("thinking", "redacted_thinking"):
                self.thinking = True
            if kind == "content_block_delta" and delta.get("type") == "text_delta":
                piece = delta.get("text")
            elif kind == "content_block_start":
                piece = text_content([block])
            else:
                piece = text_content(frame.get("content"))
            self.done |= kind == "message_stop"
            tokens = usage.get("output_tokens")
        else:
            choice = (frame.get("choices") or [{}])[0]
            part = choice.get("delta") or choice.get("message") or {}
            self.thinking |= bool(part.get("reasoning_content") or part.get("reasoning"))
            piece = text_content(part.get("content"))
            self.done |= bool(choice.get("finish_reason"))
            tokens = usage.get("completion_tokens")
            details = usage.get("completion_tokens_details") or {}
            hidden = details.get("reasoning_tokens")
            if isinstance(tokens, int) and isinstance(hidden, int) and 0 <= hidden <= tokens:
                tokens -= hidden
                self.thinking = False
        if isinstance(tokens, int) and 0 < tokens < 1_000_000:
            self.usage = tokens
        if not isinstance(piece, str) or not piece:
            return
        # A few local gateways wrap thoughts in tags instead of separate fields.
        piece = self.pending_tag + piece
        self.pending_tag = ""
        # A tag may itself be delivered in multiple token deltas.
        pos = piece.rfind("<")
        if pos >= 0:
            tail = piece[pos:]
            if any(tag.startswith(tail) and tag != tail for tag in ("<think>", "</think>")):
                piece, self.pending_tag = piece[:pos], tail
        for fragment in re.split(r"(</?think>)", piece):
            if fragment in ("<think>", "</think>"):
                self.in_thought = fragment == "<think>"
                self.thinking = True
            elif not self.in_thought and fragment:
                self.visible += fragment
                if fragment.strip():
                    if self.first is None:
                        self.first = now
                    self.last = now

    def report(self, headers_ms: int, elapsed_ms: int, streamed: bool) -> dict:
        if streamed and not self.done:
            raise HTTPException(502, "数据流提前结束，请重新测速")
        if self.first is None or self.last is None:
            raise HTTPException(502, "模型未返回可见正文，请检查模型类型或降低思考强度")
        # Hidden reasoning cannot be counted as text generated after the first visible token.
        estimated = self.usage is None or self.thinking
        count = self.usage
        if estimated:
            # Fixed counting prompt: estimate numbers, punctuation and whitespace separately.
            count = len(re.findall(r"\d{1,3}|[A-Za-z]{1,4}|[^\w\s]|[^\x00-\x7F]|\s", self.visible))
            count = max(count, 1)
        span = self.last - self.first
        # One buffered response or coalesced chunks cannot measure decode throughput.
        tps = round((count - 1) / span, 1) if streamed and span >= 0.02 and count > 1 else None
        return {
            "ok": True, "headers_ms": headers_ms, "latency_ms": elapsed_ms,
            "ttft_ms": round(self.first * 1000) if streamed else None,
            "tps": tps, "output_tokens": count, "estimated": estimated, "streamed": streamed,
        }


async def probe(settings: Settings) -> dict:
    base, headers = connection(settings)
    anthropic = settings.model_provider == ModelProvider.ANTHROPIC
    body = {
        "model": settings.model_name, "stream": True,
        "messages": [{"role": "user", "content": PROMPT}], **reasoning_options(settings),
    }
    if anthropic:
        budget = body.get("thinking", {}).get("budget_tokens", 0)
        body["max_tokens"] = budget + 128 if budget else 1024 if "thinking" in body else 128
        url = base + "/messages"
    else:
        body["stream_options"] = {"include_usage": True}
        modern = reasoning_model(settings) or base.startswith("https://api.openai.com/")
        limit_key = "max_completion_tokens" if modern else "max_tokens"
        body[limit_key] = 1024 if reasoning_model(settings) else 128
        url = base + "/chat/completions"
    sample = Sample()
    async with asyncio.timeout(45), async_client(settings, timeout=35) as client:
        start = time.monotonic()
        async with client.stream("POST", url, headers=headers, json=body) as response:
            headers_ms = round((time.monotonic() - start) * 1000)
            _check_status(response)
            streamed = "text/event-stream" in response.headers.get("content-type", "").lower()
            if streamed:
                async for event in _events(response):
                    if event is None:
                        sample.done = True
                        break
                    sample.read(event, time.monotonic() - start, anthropic)
                    if anthropic and sample.done:
                        break
            else:
                sample.read(await _read_json(response, MAX_REPLY_BYTES), time.monotonic() - start, anthropic)
    return sample.report(headers_ms, round((time.monotonic() - start) * 1000), streamed)
