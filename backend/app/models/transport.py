"""HTTP clients for per-account model calls. CLI clients keep their own network settings."""

from __future__ import annotations

import asyncio

import httpx
from fastapi import HTTPException

from app.config import ModelProvider, Settings
from app.models.options import anthropic_root
from app.security.model_endpoints import destinations

MAX_RESPONSE_BYTES = 8 * 1024 * 1024


class _BoundedStream(httpx.SyncByteStream, httpx.AsyncByteStream):
    """Cap SDK responses, including chunked data and non-success bodies, before buffering."""

    def __init__(self, response: httpx.Response):
        self.stream = response.stream
        self.remaining = MAX_RESPONSE_BYTES
        self.encoding = response.headers.get("content-encoding", "identity").lower()

    def _check(self, chunk: bytes) -> bytes:
        # We request identity encoding to bound memory before HTTPX decompresses anything.
        if self.encoding != "identity":
            raise HTTPException(502, "模型服务未按请求返回未压缩数据")
        self.remaining -= len(chunk)
        if self.remaining < 0:
            raise HTTPException(502, "模型接口返回的数据过大")
        return chunk

    def __iter__(self):
        for chunk in self.stream:
            yield self._check(chunk)

    async def __aiter__(self):
        async for chunk in self.stream:
            yield self._check(chunk)

    def close(self):
        self.stream.close()

    async def aclose(self):
        await self.stream.aclose()


def _bounded(response: httpx.Response) -> httpx.Response:
    response.headers.pop("set-cookie", None)
    response.stream = _BoundedStream(response)
    return response


def connection(settings: Settings) -> tuple[str, dict[str, str]]:
    key = settings.model_api_key
    base = settings.model_base_url.rstrip("/")
    if settings.model_provider == ModelProvider.ANTHROPIC:
        return anthropic_root(base) + "/v1", {"x-api-key": key, "anthropic-version": "2023-06-01"}
    return base, {"Authorization": "Bearer " + key} if key else {}


def _pinned(request: httpx.Request, settings: Settings, ip: str) -> httpx.Request:
    base, headers = connection(settings)
    completion = "/messages" if settings.model_provider == ModelProvider.ANTHROPIC else "/chat/completions"
    route = {"GET": "/models", "POST": completion}.get(request.method)
    if not route or request.url.copy_with(query=None) != httpx.URL(base + route):
        raise HTTPException(422, "模型请求与配置的接口不一致")

    # Never forward SDK environment credentials, cookies, organization or project headers.
    # Use the validated IP for TCP, preserving the configured name for TLS and HTTP routing.
    headers.update({"Host": request.url.netloc.decode("ascii"), "Accept-Encoding": "identity",
                    "Accept": "application/json", "User-Agent": "CodeSentry/1"})
    if request.method == "POST":
        headers["Content-Type"] = "application/json"
    return httpx.Request(
        request.method, request.url.copy_with(host=ip), headers=headers, content=request.content,
        extensions={"sni_hostname": request.url.raw_host.decode("ascii"),
                    "timeout": request.extensions.get("timeout", {})},
    )


# Each response releases its socket, even if the enclosing task is cancelled or its
# LangChain client is discarded. The SDK must never pool by IP across different hosts.
_LIMITS = httpx.Limits(max_keepalive_connections=0)


class _Transport(httpx.HTTPTransport):
    def __init__(self, settings: Settings):
        super().__init__(trust_env=False, limits=_LIMITS)
        self.settings = settings

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        ips = destinations(self.settings.model_base_url, self.settings)[:3]
        while True:
            ip = ips.pop(0)
            try:
                return _bounded(super().handle_request(_pinned(request, self.settings, ip)))
            except httpx.ConnectError:
                if not ips:
                    raise


class _AsyncTransport(httpx.AsyncHTTPTransport):
    def __init__(self, settings: Settings):
        super().__init__(trust_env=False, limits=_LIMITS)
        self.settings = settings

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        async with asyncio.timeout(6):
            ips = (await asyncio.to_thread(destinations, self.settings.model_base_url, self.settings))[:3]
        while True:
            ip = ips.pop(0)
            try:
                return _bounded(await super().handle_async_request(_pinned(request, self.settings, ip)))
            except httpx.ConnectError:
                if not ips:
                    raise


def sync_client(settings: Settings) -> httpx.Client:
    return httpx.Client(transport=_Transport(settings), trust_env=False, follow_redirects=False, timeout=120)


def async_client(settings: Settings, timeout: float = 120) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=_AsyncTransport(settings), trust_env=False,
                             follow_redirects=False, timeout=timeout)
