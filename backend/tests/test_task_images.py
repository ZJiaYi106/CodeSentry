"""Pasted images travel as multimodal input, under the submitting account only."""

import base64
import json
from io import BytesIO

import httpx
import pytest
from fastapi import HTTPException
from PIL import Image, PngImagePlugin
from sse_starlette.sse import AppStatus

from app import main
from app.api import history, routes
from app.models import vision
from app.security.accounts import database

TASKS = "/api/v1/tasks"
PROFILE = {"provider": "openai", "base_url": "https://api.openai.com/v1",
           "api_key": "fake-test-only", "label": "vision", "model": "vision-example"}


def picture(fmt="PNG", color="purple"):
    buf = BytesIO()
    meta = PngImagePlugin.PngInfo()
    meta.add_text("Comment", "private-image-metadata")
    Image.new("RGB", (48, 20), color).save(buf, format=fmt, pnginfo=meta)
    return f"data:image/{fmt.lower()};base64," + base64.b64encode(buf.getvalue()).decode()


def register(client, username):
    res = client.post("/api/v1/auth/register", json={"username": username, "password": "temporary-pass"})
    assert res.status_code == 201
    return res.json()["id"]


@pytest.fixture
def browser(client, monkeypatch):
    monkeypatch.setattr(routes, "_tasks", {})
    monkeypatch.setattr(routes, "_task_refs", {})
    monkeypatch.setattr(AppStatus, "should_exit_event", None)
    client.uid = register(client, "alice")
    return client


@pytest.fixture
def upstream(monkeypatch):
    requests = []

    async def reply(self, request, **kwargs):
        body = json.loads(request.content)
        requests.append(body)
        if request.url.path.endswith("/messages"):
            answer = {"id": "msg_1", "model": "demo", "type": "message", "role": "assistant",
                      "content": [{"type": "text", "text": "识别成功"}], "stop_reason": "end_turn",
                      "usage": {"input_tokens": 2, "output_tokens": 2}}
        else:
            content = "识别成功" if body.get("tools") else '[{"id":"1","description":"观察图像"}]'
            answer = {"id": "test", "object": "chat.completion", "created": 1, "model": "demo",
                      "choices": [{"index": 0, "finish_reason": "stop",
                                   "message": {"role": "assistant", "content": content}}]}
        return httpx.Response(200, request=request, json=answer)

    monkeypatch.setattr(httpx.AsyncClient, "send", reply)
    return requests


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP"])
def test_raster_validation_and_metadata_removal(fmt):
    url, = vision.prepare_images([picture(fmt)])
    raw = base64.b64decode(url.split(",")[1])
    assert b"private-image-metadata" not in raw
    with Image.open(BytesIO(raw)) as raster:
        assert raster.format == fmt and raster.size == (48, 20)


def test_reject_invalid_oversized_or_offline_images(browser, monkeypatch, upstream):
    task = {"task": "describe", "images": [picture()]}
    assert browser.post(TASKS, json=task).status_code == 422
    assert browser.post("/api/v1/models", json=PROFILE).status_code == 201
    for invalid in ["https://example.org/a.png", "data:image/svg+xml;base64,AAAA",
                    "data:image/png;base64,not-valid", "data:image/png;base64,AAAA",
                    picture().replace("image/png", "image/jpeg")]:
        response = browser.post(TASKS, json={**task, "images": [invalid]})
        assert response.status_code == 422 and invalid not in response.text
    assert browser.post(TASKS, json={**task, "images": [picture()] * 5}).status_code == 422
    monkeypatch.setattr(vision, "MAX_BYTES", 32)
    assert browser.post(TASKS, json=task).status_code == 413
    monkeypatch.setattr(main, "TASK_BODY_LIMIT", 64)
    assert browser.post(TASKS, json=task).status_code == 413
    assert not upstream and not browser.get(TASKS).json()


@pytest.mark.parametrize("protocol,mode", [("openai", "agent"), ("hermes", "ask"),
                                             ("anthropic", "ask"), ("openai", "single")])
def test_images_reach_sdk_without_leaking_into_history(browser, upstream, protocol, mode, test_settings):
    profile = {**PROFILE, "provider": protocol}
    assert browser.post("/api/v1/models", json=profile).status_code == 201
    images = [picture(), picture("PNG", "orange")]
    test_settings.context_compression_threshold_tokens = 150
    response = browser.post(TASKS, json={
        "task": "修复 main.py" if mode == "single" else "", "mode": mode, "images": images,
    })
    assert response.status_code == 201 and response.json()["image_count"] == 2
    tid = response.json()["task_id"]
    url = TASKS + "/" + tid
    events = browser.get(url + "/stream")
    assert upstream
    if mode == "single":
        # The fixture returns a plan without a patch, so the verifier must reject it.
        assert "event: plan" in events.text and "未生成实际修改" in events.text
    else:
        assert "event: done" in events.text, events.text
    saved = browser.get(url + "/images").json()
    assert saved == list(vision.prepare_images(images))
    blocks = [block for msg in upstream[0]["messages"] if msg["role"] == "user"
              for block in msg["content"] if isinstance(block, dict)]
    if protocol == "anthropic":
        assert [b["source"]["data"] for b in blocks if b["type"] == "image"] == [
            url.split(",")[1] for url in saved]
    else:
        assert [b["image_url"]["url"] for b in blocks if b["type"] == "image_url"] == saved
    assert vision.task_images.get() == ()
    assert "data:image" not in response.text + events.text + browser.get(url).text + browser.get(TASKS).text
    with database() as conn:
        encrypted = conn.execute("SELECT encrypted FROM task_images").fetchone()[0]
        assert saved[0].encode() not in encrypted
        assert saved[0] not in conn.execute("SELECT payload FROM task_history").fetchone()[0]
    routes._tasks.clear()
    assert browser.get(url + "/images").json() == saved
    if mode == "single":
        resumed = browser.post(url + "/resume", json={})
        assert resumed.status_code == 201 and resumed.json()["image_count"] == 2
        resumed_url = TASKS + "/" + resumed.json()["task_id"]
        browser.get(resumed_url + "/stream")
        assert saved[0] in str(upstream[-1]["messages"])
        assert browser.get(resumed_url + "/images").json() == saved
    register(browser, "bob")
    assert browser.get(url + "/images").status_code == 404
    assert not browser.get(TASKS).json()
    history.forget(browser.uid, tid)
    with pytest.raises(HTTPException):
        history.load_images(browser.uid, tid)


def test_followups_do_not_forward_previous_images(browser, upstream):
    browser.post("/api/v1/models", json=PROFILE)
    first = browser.post(TASKS, json={"task": "分析图片", "images": [picture()]}).json()["task_id"]
    browser.get(f"{TASKS}/{first}/stream")
    assert "data:image" in str(upstream.pop())
    second = browser.post(TASKS, json={"task": "继续分析", "followup_of": first}).json()["task_id"]
    browser.get(f"{TASKS}/{second}/stream")
    assert upstream and "data:image" not in str(upstream)
