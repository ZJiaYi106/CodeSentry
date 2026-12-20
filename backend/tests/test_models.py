"""Tests for model provider and prompt cache."""

from __future__ import annotations

import json
import time
from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import ValidationError

from app.config import ModelProvider, Settings, get_settings
from app.models import cache
from app.models.provider import (
    ModelNotConfigured,
    _create_anthropic_model,
    _create_hermes_model,
    _create_openai_model,
    get_model,
    reset_model_cache,
)
from app.models.cache import get_cached, invalidate_prefix, set_cached
from app.tools.file_list import ListFilesTool


# ── Model Provider ─────────────────────────────────────────

class TestModelProvider:
    def setup_method(self):
        reset_model_cache()

    def test_create_openai_returns_chat_model(self):
        model = _create_openai_model()
        from langchain_core.language_models import BaseChatModel
        assert isinstance(model, BaseChatModel)

    def test_create_anthropic_returns_chat_model(self):
        model = _create_anthropic_model()
        from langchain_core.language_models import BaseChatModel
        assert isinstance(model, BaseChatModel)

    def test_create_hermes_returns_chat_model(self):
        model = _create_hermes_model()
        from langchain_core.language_models import BaseChatModel
        assert isinstance(model, BaseChatModel)

    def test_get_model_caches(self, monkeypatch):
        monkeypatch.setattr(get_settings(), "model_api_key", "sk-test")
        reset_model_cache()
        m1 = get_model()
        m2 = get_model()
        assert m1 is m2

    def test_reset_model_cache(self, monkeypatch):
        monkeypatch.setattr(get_settings(), "model_api_key", "sk-test")
        reset_model_cache()
        m1 = get_model()
        reset_model_cache()
        m2 = get_model()
        # After reset, a new instance is created
        assert m1 is not m2

    def test_placeholder_key_raises(self, monkeypatch):
        """A cloud provider with a placeholder key must fail fast (no hang)."""
        monkeypatch.setattr(get_settings(), "model_api_key", "sk-your-api-key-here")
        reset_model_cache()
        with pytest.raises(ModelNotConfigured):
            get_model()

    def test_invalid_provider_raises(self):
        with pytest.raises(ValidationError, match="model_provider"):
            Settings(_env_file=None, model_provider="invalid_provider")

    @pytest.mark.parametrize("provider", list(ModelProvider))
    @pytest.mark.asyncio
    async def test_tool_request_reaches_transport(self, provider, test_settings, monkeypatch, tmp_path):
        """Exercise the actual SDK signature, replacing only HTTP transport."""
        test_settings.model_provider = provider
        test_settings.model_api_key = "fixture"
        requests = []

        async def respond(self, request, **kwargs):
            requests.append(json.loads(request.content))
            if provider == ModelProvider.ANTHROPIC:
                payload = {
                    "id": "msg_1", "model": "demo", "role": "assistant", "type": "message",
                    "content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn",
                    "usage": {"input_tokens": 3, "output_tokens": 1},
                }
            else:
                payload = {
                    "id": "msg_2", "model": "demo", "object": "chat.completion", "created": 1,
                    "choices": [{"index": 0, "finish_reason": "stop",
                                 "message": {"role": "assistant", "content": "ok"}}],
                }
            return httpx.Response(200, request=request, json=payload)

        monkeypatch.setattr(httpx.AsyncClient, "send", respond)
        model = get_model().bind_tools([ListFilesTool(str(tmp_path)).to_openai_function()])
        response = await model.ainvoke("List files")
        assert response.content == "ok"
        assert len(requests) == 1
        assert "list_files" in str(requests[0]["tools"])
        assert "request_timeout" not in requests[0]


# ── Prompt Cache ───────────────────────────────────────────

class TestPromptCache:
    @pytest.mark.asyncio
    async def test_redis_recovery_drops_stale_fallback(self, monkeypatch):
        await set_cached("plan", "input", "old")
        redis = AsyncMock()
        redis.get.return_value = "fresh"
        monkeypatch.setattr(cache, "_get_redis", AsyncMock(return_value=redis))
        assert await get_cached("plan", "input") == "fresh"
        redis.__aexit__.assert_awaited_once()
        redis.get.side_effect = ConnectionError("offline")
        assert await get_cached("plan", "input") is None

    @pytest.mark.asyncio
    async def test_memory_expiry(self, monkeypatch, test_settings):
        test_settings.prompt_cache_ttl_seconds = 10
        monkeypatch.setattr(time, "time", lambda: 100)
        await set_cached("plan", "input", "answer")
        assert await get_cached("plan", "input") == "answer"
        monkeypatch.setattr(time, "time", lambda: 110)
        assert await get_cached("plan", "input") is None
        assert not cache._memory_cache

    @pytest.mark.asyncio
    async def test_memory_capacity(self, monkeypatch):
        monkeypatch.setattr(cache, "MAX_CACHE_ENTRIES", 2)
        for name in ("one", "two", "one", "three"):
            await set_cached("plan", name, name)
        assert await get_cached("plan", "two") is None
        assert await get_cached("plan", "one") == "one"
        assert await get_cached("plan", "three") == "three"
        await set_cached("plan", "big", "x" * (cache.MAX_CACHE_VALUE_CHARS + 1))
        assert await get_cached("plan", "big") is None
        assert len(cache._memory_cache) == 2

    @pytest.mark.asyncio
    async def test_cache_miss_then_hit(self):
        await invalidate_prefix("test")
        result = await get_cached("test", "hello world")
        assert result is None  # Miss

        await set_cached("test", "hello world", "cached_value")
        result = await get_cached("test", "hello world")
        assert result == "cached_value"  # Hit

    @pytest.mark.asyncio
    async def test_different_prefixes_independent(self):
        await invalidate_prefix("test_a")
        await invalidate_prefix("test_b")
        await set_cached("test_a", "key1", "value_a")
        await set_cached("test_b", "key1", "value_b")

        assert await get_cached("test_a", "key1") == "value_a"
        assert await get_cached("test_b", "key1") == "value_b"

    @pytest.mark.asyncio
    async def test_invalidate_prefix(self):
        await invalidate_prefix("test_inv")
        await set_cached("test_inv", "key1", "v1")
        await set_cached("test_inv", "key2", "v2")

        count = await invalidate_prefix("test_inv")
        assert count >= 2

        assert await get_cached("test_inv", "key1") is None
        assert await get_cached("test_inv", "key2") is None

    @pytest.mark.asyncio
    async def test_different_content_different_keys(self):
        await invalidate_prefix("test_diff")
        await set_cached("test_diff", "content_A", "val_A")
        await set_cached("test_diff", "content_B", "val_B")

        assert await get_cached("test_diff", "content_A") == "val_A"
        assert await get_cached("test_diff", "content_B") == "val_B"
        # Different content should NOT match
        assert await get_cached("test_diff", "content_C") is None
