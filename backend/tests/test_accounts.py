"""Account boundaries through real HTTP sessions, isolated storage and offline model doubles."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from httpx import ASGITransport, AsyncClient
from sse_starlette.sse import AppStatus

from app.agents import graph
from app.api import models, routes
from app.audit import logger
from app.config import ModelProvider, account_id, get_settings, model_scope
from app.main import create_app
from app.memory import long_term
from app.models import cache, provider
from app.security.accounts import COOKIE, database, find_project
from app.tools import run_tests

PROFILE = {
    "label": "我的模型", "provider": "openai", "model": "demo", "make_default": True,
    "base_url": "https://api.openai.com/v1", "api_key": "profile-secret",
}
PASSWORD = "temporary-password"


@pytest.fixture
async def browsers(monkeypatch):
    monkeypatch.setattr(routes, "_tasks", {})
    monkeypatch.setattr(routes, "_task_refs", {})
    monkeypatch.setattr(AppStatus, "should_exit_event", None, raising=False)
    app = create_app()

    def client():
        return AsyncClient(transport=ASGITransport(app=app), base_url="http://test/api/v1/",
                           headers={"X-CodeSentry": "1"})

    async with client() as first, client() as second:
        try:
            yield first, second
        finally:
            await routes.shutdown_tasks()


async def register(client, name):
    response = await client.post("auth/register", json={"username": name, "password": PASSWORD})
    assert response.status_code == 201
    return response


@pytest.fixture
async def users(browsers):
    for name, client in zip(("Alice", "Bob"), browsers):
        client.uid = (await register(client, name)).json()["id"]
    return browsers


async def submit(client, task="分析项目", **kwargs):
    response = await client.post("tasks", json={"task": task, **kwargs})
    assert response.status_code == 201
    return "tasks/" + response.json()["task_id"]


async def complete(client, url):
    async with asyncio.timeout(5):
        response = await client.get(url + "/stream")
    assert response.status_code == 200
    assert "event: done" in response.text or "event: error" in response.text
    return response.text


async def test_session_access_rotation_and_logout(browsers):
    alice, anonymous = browsers
    assert (await alice.get("auth/session")).json() is None
    for path in ("auth/me", "tasks", "models", "projects", "browse"):
        assert (await anonymous.get(path)).status_code == 401
    response = await register(alice, "Alice")
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and "path=/api/v1" in cookie
    assert response.headers["cache-control"] == "no-store"
    uid = response.json()["id"]
    assert (await alice.get("auth/session")).json() == {"id": uid, "username": "Alice"}
    credentials = {"username": "alice", "password": PASSWORD}
    assert (await anonymous.post("auth/register", json=credentials)).status_code == 409
    assert (await anonymous.post("auth/login", json={**credentials, "password": "incorrect"})).status_code == 401
    assert (await alice.post("auth/logout", headers={"origin": "https://outside.invalid"})).status_code == 403
    assert (await alice.get("tasks", headers={"X-CodeSentry-Account": "stale"})).status_code == 401
    stale = alice.cookies[COOKIE]
    assert (await alice.post("auth/login", json=credentials)).json()["id"] == uid
    assert (await anonymous.get("auth/me", headers={"Cookie": f"{COOKIE}={stale}"})).status_code == 401
    current = alice.cookies[COOKIE]
    with database() as conn:
        assert conn.execute("SELECT password FROM users").fetchone()[0].startswith("$argon2")
        assert conn.execute("SELECT digest FROM sessions").fetchone()[0] != current
    assert (await alice.post("auth/logout")).status_code == 200
    assert (await anonymous.get("auth/me", headers={"Cookie": f"{COOKIE}={current}"})).status_code == 401


async def test_models_are_private_and_do_not_inherit_cli_secrets(users, test_settings):
    alice, bob = users
    test_settings.model_api_key = "private-operator-key"
    assert models.model_settings(alice.uid, None)[0].model_api_key == ""
    response = await alice.post("models", json=PROFILE)
    assert response.status_code == 201 and "api_key" not in response.text
    data = response.json()
    mid = data["id"]
    assert data["has_key"] is True
    catalog = (await alice.get("models")).json()
    assert catalog["default_id"] == mid and catalog["models"] == [data]
    with database() as conn:
        assert PROFILE["api_key"].encode() not in conn.execute("SELECT secret FROM models").fetchone()[0]
    assert (await bob.get("models")).json()["models"] == []
    foreign = "models/" + mid
    for method, path, payload in [
        ("PUT", foreign, PROFILE), ("DELETE", foreign, None),
        ("PUT", foreign + "/default", None), ("POST", foreign + "/test", None),
        ("POST", "models/test", {**PROFILE, "existing_id": mid, "api_key": ""}),
        ("POST", "tasks", {"task": "test", "model_id": mid}),
    ]:
        assert (await bob.request(method, path, json=payload)).status_code == 404
    assert (await bob.post("models", json=PROFILE)).status_code == 201
    updated = {**PROFILE, "label": "新名称", "api_key": ""}
    assert (await alice.put(foreign, json=updated)).status_code == 200
    assert models.model_settings(alice.uid, None)[0].model_api_key == PROFILE["api_key"]
    assert models.model_settings(alice.uid, "")[0].model_api_key == ""
    changed = {**updated, "base_url": "https://api.deepseek.com/v1", "existing_id": mid}
    assert (await alice.put(foreign, json=changed)).status_code == 422
    assert (await alice.post("models/test", json=changed)).status_code == 422
    second = (await alice.post("models", json=PROFILE)).json()["id"]
    assert (await alice.put(foreign + "/default")).json()["default_id"] == mid
    assert (await alice.delete(foreign)).status_code == 200
    assert (await alice.get("models")).json()["default_id"] == second
    assert (await alice.delete("models/" + second)).status_code == 200
    assert (await alice.get("models")).json()["default_id"] is None


async def test_model_validation_and_diagnostics_do_not_echo_input(users, monkeypatch):
    alice, _ = users
    for override in ({"base_url": "https://example.invalid"}, {"api_key": "invalid key"}, {"model": " "}):
        for path in ("models", "models/test"):
            result = await alice.post(path, json={**PROFILE, **override})
            assert result.status_code == 422
            assert PROFILE["api_key"] not in result.text and "invalid key" not in result.text
    invalid = await alice.post("auth/register", json={"username": "test", "password": "short"})
    assert invalid.status_code == 422 and "short" not in invalid.text
    failing = AsyncMock(side_effect=ValueError(PROFILE["api_key"]))
    monkeypatch.setattr(models.diagnostics, "probe", failing)
    result = await alice.post("models/test", json=PROFILE)
    assert result.status_code == 502 and PROFILE["api_key"] not in result.text
    assert (await alice.get("models")).json()["models"] == []


async def test_private_import_and_project_boundaries(users):
    alice, bob = users
    for path in ("../outside", "/host/file", ".env", "secrets.pem", ".git/config"):
        response = await alice.post("projects", json={"name": "demo", "files": [{"path": path, "content": "x"}]})
        assert response.status_code == 400
    payload = {"name": "demo", "files": [{"path": "src/demo.py", "content": "private"}]}
    pid = (await alice.post("projects", json=payload)).json()["id"]
    assert (await bob.post("projects", json={"name": "demo"})).json()["id"] != pid
    assert pid not in (await bob.get("projects")).text
    base = f"projects/{pid}"
    assert (await alice.get(base + "/files")).json() == ["src/demo.py"]
    assert (await alice.get(base + "/file?path=src/demo.py")).json()["content"] == "private"
    for path in (base + "/files", base + "/file?path=src/demo.py", "browse?project_id=" + pid):
        assert (await bob.get(path)).status_code == 404
    assert (await bob.post("tasks", json={"task": "demo", "project_id": pid})).status_code == 404
    for folder in ("..", str(find_project(alice.uid, pid)[1])):
        assert (await bob.post("tasks", json={"task": "demo", "workspace_root": folder})).status_code == 400


async def test_history_replay_and_ask_are_private_after_restart(users):
    alice, bob = users
    pid = find_project(alice.uid)[0]["id"]
    url = await submit(alice, "修复 main.py", mode="ask", project_id=pid)
    events = await complete(alice, url)
    assert "event: done" in events and "event: approval" not in events
    detail = (await alice.get(url)).json()
    assert detail["approvals"] == []
    assert all(c["tool"] not in {"run_tests", "write_patch"} for c in detail["tool_results"])
    tid = detail["task_id"]
    routes._tasks.clear()
    assert (await bob.get("tasks")).json() == []
    assert (await bob.get(url)).status_code == (await bob.get(url + "/stream")).status_code == 404
    assert (await bob.post("tasks", json={"task": "test", "followup_of": tid})).status_code == 404
    item, = (await alice.get("tasks")).json()
    assert item["mode"] == "ask" and item["project_id"] == pid
    assert item["model_label"] == "离线模式" and item["model_id"] is None
    assert await complete(alice, url) == events
    follow = await submit(alice, "继续分析", mode="ask", followup_of=tid)
    await complete(alice, follow)
    assert (await alice.get("tasks")).json()[0]["followup_of"] == tid


async def test_only_owner_controls_approvals_and_cancellation(users):
    alice, bob = users
    url = await submit(alice, "Fix main.py", mode="agent")
    async with asyncio.timeout(4):
        while not (approvals := (await alice.get(url)).json()["approvals"]):
            await asyncio.sleep(0.01)
    action = {"approval_id": approvals[0]["id"], "action": "reject"}
    assert (await bob.post(url + "/approve", json=action)).status_code == 404
    assert (await bob.post(url + "/cancel")).status_code == 404
    assert (await alice.get(url)).json()["status"] == "running"
    assert (await alice.post(url + "/approve", json=action)).status_code == 200
    assert "event: error" in await complete(alice, url)


async def test_concurrent_tasks_pin_their_own_model_client_and_key(users, monkeypatch):
    started, release = asyncio.Event(), asyncio.Event()
    results = {}

    async def runner(**kwargs):
        uid = account_id.get()
        client = provider.get_model()
        results[uid] = (client, model_scope.get())
        if len(results) == 2:
            started.set()
        await release.wait()
        assert provider.get_model() is client
        assert client[0] == get_settings().model_api_key
        return {"final_summary": "ok"}

    monkeypatch.setattr(graph, "run_orchestrator_agent", runner)
    monkeypatch.setitem(provider._FACTORIES, ModelProvider.OPENAI, lambda: [get_settings().model_api_key])
    keys = ["alice-private", "bob-private"]
    mids = [(await client.post("models", json={**PROFILE, "api_key": key})).json()["id"]
            for client, key in zip(users, keys)]
    urls = await asyncio.gather(*(submit(client) for client in users))
    await asyncio.wait_for(started.wait(), 3)
    for client, mid, key in zip(users, mids, keys):
        assert results[client.uid][0] == [key]
        assert (await client.delete("models/" + mid)).status_code == 200
    assert results[users[0].uid][1] != results[users[1].uid][1]
    release.set()
    for client, url in zip(users, urls):
        events = await complete(client, url)
        assert "event: done" in events and all(key not in events for key in keys)
    assert account_id.get() == model_scope.get() == ""


async def test_caches_memories_and_audit_are_scoped():
    async def as_user(user):
        token = account_id.set(user)
        try:
            with provider.use_model(get_settings(), "model-1"):
                if user == "alice":
                    await cache.set_cached("plan", "same", "private")
                    await long_term.store_memory("uses pytest", "user_preferences")
                    logger.log_event(event_type="preference")
                cached = await cache.get_cached("plan", "same")
                memories = await long_term.search_memories("pytest", "user_preferences")
                events = logger.get_recent_events()
            with provider.use_model(get_settings(), "model-2"):
                assert await cache.get_cached("plan", "same") is None
            return cached, memories, events
        finally:
            account_id.reset(token)

    cached, memories, events = await as_user("alice")
    assert cached == "private" and memories and events
    assert await as_user("bob") == (None, [], [])


async def test_private_tests_require_explicit_container(test_settings, monkeypatch, tmp_path):
    process = AsyncMock(return_value=(0, b"ok", b""))
    monkeypatch.setattr(run_tests, "run_process", process)
    with pytest.raises(ValueError, match="ACCOUNT_TEST_IMAGE"):
        await run_tests.run_account_tests(["pytest"], tmp_path, 5)
    process.assert_not_awaited()
    test_settings.account_test_image = "local-test-runner"
    await run_tests.run_account_tests(["pytest", "-q"], tmp_path, 5)
    args = process.await_args.args[0]
    assert args[:2] == ["docker", "run"]
    assert "--network=none" in args and "--read-only" in args
    assert f"type=bind,src={tmp_path},dst=/workspace,readonly" in args


async def test_provider_exceptions_stay_out_of_task_history_and_logs(users, monkeypatch, caplog):
    alice, _ = users
    assert (await alice.post("models", json=PROFILE)).status_code == 201

    async def failure(**kwargs):
        assert str(get_settings().workspace_root) == kwargs["workspace_root"]
        raise RuntimeError("provider message " + get_settings().model_api_key)

    monkeypatch.setattr(graph, "run_orchestrator_agent", failure)
    url = await submit(alice, mode="ask")
    events = await complete(alice, url)
    assert "event: error" in events and "模型调用失败" in events
    routes._tasks.clear()
    assert PROFILE["api_key"] not in events + (await alice.get(url)).text + caplog.text
    with database() as conn:
        assert PROFILE["api_key"] not in conn.execute("SELECT payload FROM task_history").fetchone()[0]


async def test_history_limits_do_not_evict_other_users(users, test_settings):
    alice, bob = users
    test_settings.task_history_limit = 1
    first = await submit(alice, mode="ask")
    await complete(alice, first)
    for task in ("first", "second"):
        await complete(bob, await submit(bob, task, mode="ask"))
    assert len(routes._tasks) == 1
    assert (await alice.get(first)).status_code == 200
    assert [t["task"] for t in (await bob.get("tasks")).json()] == ["second"]
    assert (await bob.get(first)).status_code == 404


async def test_model_endpoint_allow_list_applies_to_saved_profiles(users, test_settings):
    alice, _ = users
    local = {**PROFILE, "base_url": "http://127.0.0.1:8080/v1", "provider": "hermes", "api_key": ""}
    assert (await alice.post("models", json=local)).status_code == 422
    test_settings.model_extra_origins = "http://127.0.0.1:8080"
    assert (await alice.post("models", json=local)).status_code == 201
    test_settings.model_extra_origins = ""
    assert (await alice.post("tasks", json={"task": "demo"})).status_code == 422


async def test_task_effort_override_is_snapshot_scoped_and_replayed(users, monkeypatch):
    alice, _ = users
    observed = []

    async def runner(**kwargs):
        observed.append((get_settings().reasoning_effort, model_scope.get()))
        return {"final_summary": "done"}

    monkeypatch.setattr(graph, "run_orchestrator_agent", runner)
    await alice.post("models", json={**PROFILE, "reasoning_effort": "high"})
    for options, expected in [
        ({}, "high"), ({"reasoning_effort": "low"}, "low"),
        ({"reasoning_effort": "auto"}, "auto"), ({}, "high"),
        ({"model_id": "", "reasoning_effort": "high"}, "auto"),
    ]:
        url = await submit(alice, mode="ask", **options)
        await complete(alice, url)
        routes._tasks.clear()
        assert (await alice.get(url)).json()["reasoning_effort"] == expected
        assert (await alice.get("tasks")).json()[0]["reasoning_effort"] == expected
        assert observed[-1][0] == expected
    assert observed[0] == observed[3]
    assert len({scope for _, scope in observed}) == 4
    assert models.model_settings(alice.uid, None)[0].reasoning_effort == "high"
    for path, payload in (("models", PROFILE), ("tasks", {"task": "demo"})):
        response = await alice.post(path, json={**payload, "reasoning_effort": "unknown"})
        assert response.status_code == 422


async def test_pause_restart_and_resume_with_fresh_approval(users, monkeypatch):
    from tests.test_goal_loop import Model, GOOD, ORIGINAL
    from app.api import history
    alice, bob = users
    project = find_project(alice.uid)[1]
    (project / "calc.py").write_text(ORIGINAL)
    (project / "test_calc.py").write_text("def test_calc(): assert True\n")
    await alice.post("models", json={**PROFILE})
    model = Model(mode="good")
    monkeypatch.setattr(provider, "get_model", lambda: model)
    monkeypatch.setattr(run_tests, "run_account_tests", AsyncMock(return_value=(0, b"1 passed", b"")))
    url = await submit(alice, "Fix calc.py", mode="agent")

    async def pending(path, tool):
        async with asyncio.timeout(4):
            while True:
                detail = (await alice.get(path)).json()
                approvals = [a for a in detail["approvals"] if a["status"] == "pending"]
                if approvals:
                    assert approvals[0]["tool"] == tool
                    return {"approval_id": approvals[0]["id"], "action": "approve"}
                await asyncio.sleep(0.01)

    await alice.post(url + "/approve", json=await pending(url, "write_patch"))
    await pending(url, "run_tests")
    snapshot = history.load_task(alice.uid, url.split("/")[-1])
    assert snapshot["status"] == "paused" and "profile-secret" not in str(snapshot)
    assert snapshot["result"]["tool_results"][0]["data"]["file"] == "calc.new.py"
    assert history.load_task(bob.uid, url.split("/")[-1]) is None
    assert (await bob.post(url + "/pause")).status_code == 404
    assert (await alice.post(url + "/pause")).json()["status"] == "paused"
    routes._tasks.clear()
    assert (await bob.post(url + "/resume")).status_code == 404
    resumed = await alice.post(url + "/resume")
    assert resumed.status_code == 201
    new = "tasks/" + resumed.json()["task_id"]
    response = await pending(new, "run_tests")
    assert (await alice.post(url + "/resume")).status_code == 409
    assert (await alice.post(new + "/approve", json=response)).status_code == 200
    events = await complete(alice, new)
    assert "event: goal" in events and "event: done" in events
    detail = (await alice.get(new)).json()
    assert detail["goal"]["verification"] == "passed" and model.writes == 1
    assert len(detail["approvals"]) == 1 and (project / "calc.new.py").read_text() == GOOD
    assert (project / "calc.py").read_text() == ORIGINAL
    assert not (project / "calc.new-2.py").exists()


async def test_acceptance_commands_are_validated_before_scheduling(users):
    alice, _ = users
    for checks in [[""], ["not-a-test"], ["python -m pytest\nnpm test"], ["pytest"] * 7]:
        assert (await alice.post("tasks", json={"task": "Fix", "checks": checks})).status_code == 422
    assert (await alice.get("tasks")).json() == []
    assert not (await alice.get("runner")).json()["ready"]
