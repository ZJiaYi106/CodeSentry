"""Self-service HTTPS gateways, exercised below the SDK and HTTPX redirect handling."""

import asyncio
import socket
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException

from app.api import models
from app.config import ModelProvider
from app.models import provider, transport
from app.security import model_endpoints

API = "/api/v1/models"
HOST = "relay.example.org"
BASE = f"https://{HOST}:8443/prefix/v1"
PUBLIC = "93.184.216.34"
KEY = "user-key-for-relay"
PROFILE = dict(label="relay", model="demo", provider="openai", base_url=BASE, api_key=KEY)


@pytest.fixture
def relay(monkeypatch):
    state = SimpleNamespace(answers=[PUBLIC], lookups=[], requests=[], redirect=False)

    def lookup(host, port, **kwargs):
        state.lookups.append((host, port))
        return [(None, None, None, None, (ip, port)) for ip in state.answers]

    monkeypatch.setattr(model_endpoints, "socket", SimpleNamespace(
        getaddrinfo=lookup, SOCK_STREAM=socket.SOCK_STREAM))

    def send(self, request):
        state.requests.append(request)
        if state.redirect:
            return httpx.Response(307, headers={"location": "https://other.example.org/v1/messages"})
        if request.method == "GET":
            return httpx.Response(200, json={"data": [{"id": "demo"}]})
        if request.url.path.endswith("/messages"):
            return httpx.Response(200, json={
                "id": "msg_1", "model": "demo", "role": "assistant", "type": "message",
                "content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn",
                "usage": {"input_tokens": 3, "output_tokens": 1},
            })
        return httpx.Response(200, json={
            "id": "msg_2", "model": "demo", "object": "chat.completion", "created": 1,
            "choices": [{"index": 0, "finish_reason": "stop",
                         "message": {"role": "assistant", "content": "ok"}}],
        })

    async def async_send(self, request):
        return send(self, request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", async_send)
    return state


def register(client, username):
    client.headers["X-CodeSentry"] = "1"
    res = client.post("/api/v1/auth/register", json={"username": username, "password": "temporary-value"})
    assert res.status_code == 201
    return res.json()["id"]


def test_account_relays_are_private_and_cannot_retarget_keys(client, relay, test_settings):
    test_settings.model_extra_origins = "http://127.0.0.1:8765"
    alice = register(client, "alice")
    saved = client.post(API, json=PROFILE)
    assert saved.status_code == 201 and KEY not in saved.text
    mid = saved.json()["id"]
    draft = dict(PROFILE, api_key="", existing_id=mid)
    assert client.post(API + "/discover", json=draft).json()["models"] == ["demo"]
    assert client.post(API + "/test", json=draft).json()["ok"]
    assert client.post(f"{API}/{mid}/test").json()["ok"]
    assert [req.url.path for req in relay.requests] == [
        "/prefix/v1/models", "/prefix/v1/chat/completions", "/prefix/v1/chat/completions"]
    assert all(req.headers["authorization"] == "Bearer " + KEY for req in relay.requests)
    for change in ({"base_url": BASE + "/other"}, {"provider": "anthropic"},
                   {"base_url": "https://other.example.org/v1"}):
        changed = {**draft, **change}
        assert client.put(f"{API}/{mid}", json=changed).status_code == 422
        for path in ("/discover", "/test"):
            assert client.post(API + path, json=changed).status_code == 422

    bob = register(client, "bob")
    assert HOST not in client.get(API).text and "127.0.0.1" not in client.get(API).text
    assert client.post(API + "/discover", json=draft).status_code == 404
    assert client.post(f"{API}/{mid}/test").status_code == 404
    assert client.put(f"{API}/{mid}", json=PROFILE).status_code == 404
    assert client.delete(f"{API}/{mid}").status_code == 404
    assert len(relay.requests) == 3
    other = client.post(API, json=dict(PROFILE, api_key="other-key")).json()
    assert other["last_test"] is None and other["id"] != mid
    assert models.model_settings(alice, None)[0].model_api_key == KEY
    assert models.model_settings(bob, None)[0].model_api_key == "other-key"


@pytest.mark.parametrize("url", [
    "http://relay.example.org", "https://192.168.0.5/v1", "https://127.0.0.1",
    "https://localhost:8080/v1", "https://service.local", "https://metadata.google.internal",
    "https://[::1]", "https://[::ffff:127.0.0.1]", "https://[fc00::1]", "https://[fe80::1%25en0]",
    "https://[64:ff9b::1]", "https://[2002:7f00:1::]", "https://100.64.0.1", "https://169.254.169.254",
    "https://168.63.129.16", "https://224.0.0.1", "https://0.0.0.0", "https://2130706433",
    "https://0177.0.0.1", "https://0x7f.1", "https://relay.example.org:0", "https://relay.example.org:65536",
    "https://user:pass@relay.example.org", BASE + "?key=value", BASE + "#foo", BASE + "/../admin",
    BASE + "/%2e%2e", BASE + "\\other", BASE + "\npath", "https://not_a_host.example.org",
])
def test_invalid_addresses_rejected_before_resolution(url, relay):
    with pytest.raises(HTTPException) as caught:
        model_endpoints.validate_endpoint(url)
    assert caught.value.status_code == 422
    assert not relay.requests and not relay.lookups


def test_revalidate_all_answers_at_save_and_each_connection(client, relay):
    register(client, "alice")
    relay.answers = [PUBLIC, "fd00::1"]
    for suffix in ("", "/discover", "/test"):
        result = client.post(API + suffix, json=PROFILE)
        assert result.status_code == 422 and KEY not in result.text
    assert not relay.requests and not client.get(API).json()["models"]
    relay.answers = [PUBLIC]
    mid = client.post(API, json=PROFILE).json()["id"]
    relay.answers = ["127.0.0.1"]
    assert client.post(f"{API}/{mid}/test").status_code == 422
    relay.answers = []
    assert client.post(f"{API}/{mid}/test").status_code == 502
    assert not relay.requests
    relay.answers = ["2606:4700:4700::1111"]
    assert client.post(f"{API}/{mid}/test").json()["ok"]
    assert relay.requests[0].url.host == relay.answers[0]
    assert relay.lookups == [(HOST + ".", 8443)] * 7


@pytest.fixture
def proxy_dns(monkeypatch, relay):
    relay.answers = ["198.18.0.104"]
    resolver = SimpleNamespace(queries=[], answers={"A": [PUBLIC], "AAAA": []}, status=200, name=HOST)
    send = httpx.HTTPTransport.handle_request

    def resolve(self, request):
        if request.url.host != "1.1.1.1":
            return send(self, request)
        resolver.queries.append(request)
        kind = request.url.params["type"]
        code = {"A": 1, "AAAA": 28}[kind]
        return httpx.Response(resolver.status, json={
            "Status": 0, "Question": [{"name": resolver.name, "type": code}],
            "Answer": [{"type": code, "data": ip} for ip in resolver.answers[kind]],
        })

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", resolve)
    return resolver


def test_proxy_dns_only_receives_hostname_and_never_model_credentials(client, relay, proxy_dns):
    register(client, "alice")
    result = client.post(API + "/discover", json=PROFILE)
    assert result.status_code == 200 and result.json()["models"] == ["demo"]
    assert [q.url.params["type"] for q in proxy_dns.queries] == ["A", "AAAA"]
    for req in proxy_dns.queries:
        assert req.url.scheme == "https" and req.url.path == "/dns-query"
        assert req.url.params["name"] == HOST and len(req.url.params) == 2
        assert req.headers["host"] == req.extensions["sni_hostname"] == "cloudflare-dns.com"
        assert not {"authorization", "x-api-key", "cookie"}.intersection(req.headers)
        assert KEY not in str(req.url) and not req.content
    request, = relay.requests
    assert request.url.host == PUBLIC and request.url.path == "/prefix/v1/models"
    assert request.headers["authorization"] == "Bearer " + KEY
    assert request.extensions["sni_hostname"] == HOST
    saved = client.post(API, json=PROFILE).json()
    assert saved["base_url"] == BASE
    # A subsequent lookup must reject even a single private answer, including in IPv6.
    proxy_dns.answers["AAAA"] = ["fd00::1"]
    assert client.post(f"{API}/{saved['id']}/test").status_code == 422
    assert len(relay.requests) == 1


def test_no_external_dns_for_literal_mixed_private_or_disabled_lookups(relay, proxy_dns, test_settings):
    for url, answers in [
        ("https://198.18.0.104/v1", []), (BASE, ["198.18.1.9", "127.0.0.1"]),
        (BASE, ["10.0.0.1"]), (BASE, ["198.18.1.9", PUBLIC]),
    ]:
        relay.answers = answers
        with pytest.raises(HTTPException) as error:
            model_endpoints.destinations(url, test_settings)
        assert error.value.status_code == 422
    test_settings.model_fake_ip_dns = False
    relay.answers = ["198.18.0.104"]
    with pytest.raises(HTTPException) as error:
        model_endpoints.destinations(BASE, test_settings)
    assert error.value.status_code == 422 and "Fake-IP" in error.value.detail
    assert not proxy_dns.queries and not relay.requests


@pytest.mark.parametrize("failure", ["redirect", "empty", "wrong_name", "malformed", "fake", "private"])
def test_proxy_dns_fails_closed(client, relay, proxy_dns, failure):
    register(client, "alice")
    if failure == "redirect":
        proxy_dns.status = 307
    elif failure == "wrong_name":
        proxy_dns.name = "other.example.org"
    else:
        proxy_dns.answers["A"] = {
            "empty": [], "malformed": ["invalid"], "fake": ["198.18.1.1"], "private": ["169.254.169.254"],
        }[failure]
    response = client.post(API + "/test", json=PROFILE)
    assert response.status_code == (422 if failure in ("fake", "private") else 502)
    assert KEY not in response.text and not relay.requests


@pytest.mark.parametrize("protocol", list(ModelProvider))
async def test_both_sdk_clients_pin_dns_and_only_send_account_headers(
        protocol, relay, test_settings, monkeypatch):
    monkeypatch.setenv("OPENAI_PROJECT_ID", "operator-project")
    monkeypatch.setenv("OPENAI_ORG_ID", "operator-org")
    monkeypatch.setenv("ANTHROPIC_CUSTOM_HEADERS", "X-Private: operator-private")
    monkeypatch.setenv("HTTPS_PROXY", "http://localhost:9999")
    settings = test_settings.model_copy(update={
        "model_base_url": BASE, "model_provider": protocol, "model_api_key": KEY,
    })
    with provider.use_model(settings, "test"):
        model = provider.get_model()
        assert (await model.ainvoke("demo")).content == "ok"
        assert (await asyncio.to_thread(model.invoke, "demo")).content == "ok"
    assert relay.lookups == [(HOST + ".", 8443)] * 2 and len(relay.requests) == 2
    for req in relay.requests:
        assert req.url.host == PUBLIC and req.url.port == 8443
        assert req.extensions["sni_hostname"] == HOST and req.headers["host"] == HOST + ":8443"
        assert "operator-" not in str(list(req.headers.items()))
        if protocol == ModelProvider.ANTHROPIC:
            assert req.headers["x-api-key"] == KEY and "authorization" not in req.headers
            assert req.url.path == "/prefix/v1/messages"
        else:
            assert req.headers["authorization"] == "Bearer " + KEY
            assert req.url.path == "/prefix/v1/chat/completions"


@pytest.mark.parametrize("protocol", list(ModelProvider))
async def test_sdk_refuses_redirect_and_later_private_answer(protocol, relay, test_settings):
    relay.redirect = True
    settings = test_settings.model_copy(update={
        "model_base_url": BASE, "model_provider": protocol, "model_api_key": KEY,
    })
    with provider.use_model(settings, "relay"):
        model = provider.get_model()
        with pytest.raises(Exception) as status:
            await model.ainvoke("demo")
        assert getattr(status.value, "status_code", None) == 307
        assert len(relay.lookups) == len(relay.requests) == 1
        relay.answers = ["10.0.0.2"]
        relay.redirect = False
        with pytest.raises(Exception) as blocked:
            await model.ainvoke("demo")
        assert isinstance(blocked.value.__cause__, HTTPException)
        assert len(relay.requests) == 1


@pytest.mark.parametrize("encoding", ["identity", "gzip"])
async def test_relay_response_limits_before_sdk_buffering(relay, test_settings, monkeypatch, encoding):
    monkeypatch.setattr(transport, "MAX_RESPONSE_BYTES", 8)
    test_settings.model_base_url = BASE

    def reply(self, request):
        assert request.headers["accept-encoding"] == "identity"
        return httpx.Response(200, headers={"content-encoding": encoding},
                              stream=httpx.ByteStream(b"oversized response"))

    async def async_reply(self, request):
        return reply(self, request)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", reply)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", async_reply)
    async with transport.async_client(test_settings) as client:
        with pytest.raises(HTTPException) as error:
            await client.get(BASE + "/models")
        assert error.value.status_code == 502
    with transport.sync_client(test_settings) as client:
        with pytest.raises(HTTPException) as error:
            client.get(BASE + "/models")
        assert error.value.status_code == 502


async def test_keyless_hermes_does_not_forward_environment_credentials(relay, test_settings, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "operator-key")
    settings = test_settings.model_copy(update={
        "model_base_url": BASE, "model_provider": ModelProvider.HERMES, "model_api_key": "",
    })
    with provider.use_model(settings, "relay"):
        assert (await provider.get_model().ainvoke("demo")).content == "ok"
    assert "authorization" not in relay.requests[0].headers
    assert "operator-key" not in str(list(relay.requests[0].headers.items()))
