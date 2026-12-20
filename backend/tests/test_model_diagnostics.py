"""Model discovery, stream timing, profile persistence and actual SDK options."""

from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace

import httpx
import pytest

from app.api import models
from app.config import ModelProvider
from app.models import diagnostics, provider
from app.models.options import text_content
from app.security.accounts import database, initialize

API = "/api/v1/models"
KEY = "private-fixture-key"
ENDPOINT = {"base_url": "https://api.openai.com/v1", "provider": "openai", "api_key": KEY}
PROFILE = {**ENDPOINT, "label": "代码助手", "model": "test-model", "reasoning_effort": "high"}


@pytest.fixture
def browser(client):
    response = client.post("/api/v1/auth/register", json={"username": "alice", "password": "long-password"})
    assert response.status_code == 201
    client.uid = response.json()["id"]
    return client


def intercept(monkeypatch, respond):
    requests = []

    async def fake_send(client, request, **kwargs):
        requests.append(request)
        assert not client.follow_redirects and kwargs.get("follow_redirects") is not True
        return respond(request)

    monkeypatch.setattr(httpx.AsyncClient, "send", fake_send)
    return requests


def test_model_schema_upgrade_preserves_existing_account_and_profile(test_settings):
    root = test_settings.codesentry_data_dir
    root.mkdir(exist_ok=True, parents=True)
    conn = sqlite3.connect(root / "accounts.sqlite3")
    conn.executescript("""
        CREATE TABLE models(id TEXT PRIMARY KEY, owner TEXT, label TEXT, provider TEXT, model TEXT,
                            base_url TEXT, secret BLOB, revision TEXT, created INTEGER);
        INSERT INTO models VALUES('m','a','demo','hermes','demo','https://api.openai.com/v1',NULL,'rev',1);
    """)
    conn.close()
    initialize()
    initialize()
    with database() as conn:
        row = conn.execute("SELECT * FROM models WHERE id='m'").fetchone()
        assert row["reasoning_effort"] == "auto"
        assert row["revision"] == "rev" and row["last_test"] is None
    assert models.model_settings("a", "m")[1] == "rev"


def test_discovery_only_uses_owned_credentials_for_exact_origin_and_path(browser, monkeypatch):
    mid = browser.post(API, json=PROFILE).json()["id"]
    request = {**ENDPOINT, "existing_id": mid, "api_key": ""}

    def catalog(req):
        assert req.method == "GET" and str(req.url) == "https://api.openai.com/v1/models"
        assert req.headers["authorization"] == "Bearer " + KEY
        return httpx.Response(200, json={"data": [
            {"id": "alpha", "details": KEY}, {"id": "alpha"}, {"name": "beta"},
            {"id": "text-embedding-3-small"}, {"id": "tts-1"}, {"id": KEY},
            {"id": "not-text", "architecture": {"output_modalities": ["image"]}}, None,
        ]})

    requests = intercept(monkeypatch, catalog)
    result = browser.post(API + "/discover", json=request)
    assert result.status_code == 200 and KEY not in result.text, result.text
    assert result.json()["models"] == ["alpha", "beta"]
    assert result.json()["filtered"] == 5 and result.json()["latency_ms"] >= 0
    for change in ({"base_url": "https://api.openai.com/other"}, {"provider": "anthropic"},
                   {"base_url": "http://127.0.0.1:12345/v1", "api_key": "different"}):
        assert browser.post(API + "/discover", json={**request, **change}).status_code == 422
    assert browser.post("/api/v1/auth/register", json={"username": "bob", "password": "long-password"}).status_code == 201
    assert browser.post(API + "/discover", json=request).status_code == 404
    assert len(requests) == 1


def test_anthropic_discovery_paginates_without_following_remote_urls(browser, monkeypatch):
    def page(req):
        assert req.url.path == "/v1/models"
        assert req.headers["x-api-key"] == KEY and "authorization" not in req.headers
        assert "anthropic-version" in req.headers
        assert req.url.host == "api.anthropic.com"
        if "after_id" in req.url.params:
            assert req.url.params["after_id"] == "m1"
            return httpx.Response(200, json={"data": [{"id": "m2"}], "has_more": False})
        return httpx.Response(200, json={"data": [{"id": "m1"}], "has_more": True,
                                        "last_id": "m1", "next": "https://unused.invalid"})

    requests = intercept(monkeypatch, page)
    result = browser.post(API + "/discover", json={
        "provider": "anthropic", "base_url": "https://api.anthropic.com/v1/", "api_key": KEY,
    })
    assert result.json()["models"] == ["m1", "m2"]
    assert len(requests) == 2


@pytest.mark.parametrize("status", [301, 401, 429, 503])
def test_failed_discovery_returns_safe_diagnostic_without_revoking_session(browser, monkeypatch, status):
    requests = intercept(monkeypatch, lambda req: httpx.Response(status, text=KEY))
    result = browser.post(API + "/discover", json=ENDPOINT)
    assert result.status_code == 502 and KEY not in result.text and len(requests) == 1
    assert browser.get(API).status_code == 200


class TimedStream(httpx.AsyncByteStream):
    def __init__(self, clock, pieces):
        self.clock = clock
        self.pieces = pieces

    async def __aiter__(self):
        for seconds, item in self.pieces:
            self.clock.now = seconds
            if isinstance(item, bytes):
                yield item
            else:
                value = json.dumps(item, ensure_ascii=False)
                yield ("data: " + value + "\r\n\r\n").encode()


def stream(monkeypatch, pieces):
    clock = SimpleNamespace(now=0)
    clock.monotonic = lambda: clock.now
    monkeypatch.setattr(diagnostics, "time", clock)

    def reply(req):
        clock.now = 0.02
        return httpx.Response(200, headers={"content-type": "text/event-stream; charset=utf-8"},
                              stream=TimedStream(clock, pieces))

    return intercept(monkeypatch, reply)


def delta(**args):
    return {"choices": [{"delta": args}]}


def test_probe_counts_only_visible_tokens_and_persists_results_on_save(browser, monkeypatch):
    first = ("data: " + json.dumps(delta(content="第一"), ensure_ascii=False) + "\n\n").encode()
    split = first.index("第".encode()) + 1
    requests = stream(monkeypatch, [
        (.04, b": keepalive\r\n\r\n"), (.05, delta(role="assistant")), (.06, delta(content="  ")),
        (.08, delta(reasoning_content="hidden")), (.15, first[:split]), (.20, first[split:]),
        (.70, delta(content="结果")),
        (.75, {"choices": [], "usage": {"completion_tokens": 19,
                                        "completion_tokens_details": {"reasoning_tokens": 8}}}),
        (.8, b"data: [DONE]\n\n"),
    ])
    response = browser.post(API + "/test", json=PROFILE)
    result = response.json()
    assert result["ok"] and not result["estimated"] and result["streamed"]
    assert (result["headers_ms"], result["ttft_ms"], result["latency_ms"]) == (20, 200, 800)
    assert result["tps"] == 20 and result["output_tokens"] == 11
    assert "hidden" not in response.text and KEY not in response.text
    body = json.loads(requests[0].content)
    assert body["reasoning_effort"] == "high" and body["stream"] and body["stream_options"]["include_usage"]
    saved = browser.post(API, json=PROFILE).json()
    assert saved["last_test"] == result and saved["reasoning_effort"] == "high"
    assert browser.get(API).json()["models"][0]["last_test"] == result
    mid = saved["id"]
    assert models.model_settings(browser.uid, mid)[0].reasoning_effort == "high"
    edit = {**PROFILE, "api_key": "", "label": "rename"}
    assert browser.put(API + "/" + mid, json=edit).json()["last_test"] == result
    assert browser.put(API + "/" + mid, json={**edit, "reasoning_effort": "low"}).json()["last_test"] is None
    assert browser.put(API + "/" + mid, json={**edit, "api_key": "other-key"}).json()["last_test"] is None
    browser.post("/api/v1/auth/register", json={"username": "bob", "password": "long-password"})
    assert browser.post(API, json=PROFILE).json()["last_test"] is None


def test_anthropic_text_timing_excludes_thinking_and_uses_cumulative_usage(browser, monkeypatch):
    data = {**PROFILE, "provider": "anthropic", "model": "claude-sonnet-4-6",
            "base_url": "https://api.anthropic.com", "reasoning_effort": "medium"}
    requests = stream(monkeypatch, [
        (.03, {"type": "message_start", "message": {"usage": {"output_tokens": 1}}}),
        (.05, {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "hidden"}}),
        (.2, {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "1 2 "}}),
        (.5, {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "3 4"}}),
        (.6, {"type": "message_delta", "usage": {"output_tokens": 1000}}),
        (.7, {"type": "message_stop"}),
    ])
    mid = browser.post(API, json=data).json()["id"]
    r = browser.post(f"{API}/{mid}/test", json={}).json()
    assert r["ttft_ms"] == 200 and r["latency_ms"] == 700
    assert r["estimated"] and r["output_tokens"] == 7 and r["tps"] == 20
    assert requests[0].url.path == "/v1/messages"
    body = json.loads(requests[0].content)
    assert body["thinking"] == {"type": "adaptive"} and body["output_config"] == {"effort": "medium"}
    assert browser.get(API).json()["models"][0]["last_test"] == r


def test_buffered_and_missing_usage_are_honest(browser, monkeypatch):
    intercept(monkeypatch, lambda _: httpx.Response(200, json={
        "choices": [{"message": {"content": "reply"}}], "usage": {"completion_tokens": 2},
    }))
    result = browser.post(API + "/test", json=PROFILE).json()
    assert result["ok"] and not result["streamed"] and not result["estimated"]
    assert result["tps"] is None and result["ttft_ms"] is None
    stream(monkeypatch, [(.1, delta(content="all at once")), (.6, b"data: [DONE]\n\n")])
    result = browser.post(API + "/test", json=PROFILE).json()
    assert result["ttft_ms"] == 100 and result["estimated"] and result["tps"] is None


@pytest.mark.parametrize("frames", [
    [(.1, delta(content="partial"))],
    [(.1, delta(reasoning_content="thought")), (.3, b"data: [DONE]\n\n")],
    [(.1, delta(content="partial")), (.2, {"error": {"message": KEY}})],
    [(.1, b"data: not-json\n\n")],
])
def test_broken_stream_cannot_be_recommended(browser, monkeypatch, frames):
    stream(monkeypatch, frames)
    mid = browser.post(API, json=PROFILE).json()["id"]
    result = browser.post(f"{API}/{mid}/test", json={})
    assert result.status_code == 502 and KEY not in result.text
    assert browser.get(API).json()["models"][0]["last_test"]["ok"] is False


@pytest.mark.parametrize("protocol,name,effort", [
    ("openai", "gpt-5", "high"), ("hermes", "local", "low"),
    ("anthropic", "claude-sonnet-4-6", "medium"), ("anthropic", "claude-sonnet-4-5", "high"),
    ("openai", "plain", "auto"), ("anthropic", "plain", "auto"),
])
async def test_actual_agent_transport_options(monkeypatch, test_settings, protocol, name, effort):
    seen = []

    async def send(client, request, **kw):
        seen.append(json.loads(request.content))
        if protocol == "anthropic":
            payload = {"type": "message", "id": "msg_test", "model": name, "role": "assistant",
                       "content": [{"type": "thinking", "thinking": "hidden", "signature": "sig"},
                                   {"type": "text", "text": "ok"}],
                       "stop_reason": "end_turn", "usage": {"input_tokens": 1, "output_tokens": 4}}
        else:
            payload = {"id": "chatcmpl_test", "model": name, "object": "chat.completion", "created": 1,
                       "choices": [{"index": 0, "finish_reason": "stop",
                                    "message": {"role": "assistant", "content": "ok"}}]}
        return httpx.Response(200, request=request, json=payload)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    settings = test_settings.model_copy(update={"model_provider": ModelProvider(protocol),
        "model_name": name, "model_api_key": KEY, "reasoning_effort": effort})
    with provider.use_model(settings, "fixture"):
        response = await provider.get_model().ainvoke("demo")
    assert text_content(response.content) == "ok"
    body, = seen
    if effort == "auto":
        assert not {"thinking", "output_config", "reasoning_effort"}.intersection(body)
    elif protocol != "anthropic":
        assert body["reasoning_effort"] == effort
    elif "4-5" in name:
        assert body["thinking"]["budget_tokens"] == 4096 < body["max_tokens"]
    else:
        assert body["output_config"]["effort"] == effort and body["thinking"]["type"] == "adaptive"


def test_thought_tags_split_across_deltas_do_not_start_the_timer(browser, monkeypatch):
    stream(monkeypatch, [
        (.1, delta(content="<thi")), (.2, delta(content="nk>hidden")),
        (.3, delta(content="</th")), (.4, delta(content="ink>1 2")),
        (.5, delta(content=" 3")), (.7, b"data: [DONE]\n\n"),
    ])
    result = browser.post(API + "/test", json=PROFILE).json()
    assert result["ttft_ms"] == 400 and result["estimated"]
    assert result["output_tokens"] == 5


async def test_disconnect_cancels_active_provider_request(monkeypatch, test_settings):
    import asyncio
    from unittest.mock import AsyncMock

    from fastapi import HTTPException

    stopped = asyncio.Event()

    async def slow_call(_):
        try:
            await asyncio.sleep(10)
        finally:
            stopped.set()

    monkeypatch.setattr(diagnostics, "probe", slow_call)
    request = SimpleNamespace(is_disconnected=AsyncMock(return_value=True))
    with pytest.raises(HTTPException) as error:
        await asyncio.wait_for(models._connected_probe(request, test_settings), 2)
    assert error.value.status_code == 499 and stopped.is_set()
