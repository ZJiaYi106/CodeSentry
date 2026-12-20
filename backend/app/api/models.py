"""Model profiles. Secret values never form part of the HTTP response."""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import time
from collections import OrderedDict

import httpx
from cryptography.fernet import InvalidToken
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, SecretStr, field_validator

from app.api.accounts import User
from app.config import ModelProvider, ReasoningEffort, Settings, get_settings
from app.models import diagnostics
from app.models.provider import has_real_api_key
from app.security.accounts import database, new_id, vault
from app.security.model_endpoints import check_new_endpoint, validate_endpoint

router = APIRouter(prefix="/api/v1/models", tags=["models"])


class Connection(BaseModel):
    provider: ModelProvider
    base_url: str = Field(min_length=1, max_length=512)
    api_key: SecretStr | None = None

    @field_validator("api_key")
    @classmethod
    def valid_key(cls, value: SecretStr | None):
        key = value.get_secret_value().strip() if value else ""
        if len(key) > 4096 or (key and (not key.isascii() or not key.isprintable() or " " in key)):
            raise ValueError("请检查 API Key 格式")
        return SecretStr(key) if key else None


class Discovery(Connection):
    existing_id: str | None = None


class ModelInput(Connection):
    label: str = Field(min_length=1, max_length=60)
    model: str = Field(min_length=1, max_length=160)
    make_default: bool = False
    reasoning_effort: ReasoningEffort = "auto"

    @field_validator("label", "model")
    @classmethod
    def non_blank(cls, value: str):
        if not value.strip() or not value.strip().isprintable():
            raise ValueError("请检查显示名称与模型 ID")
        return value.strip()


class ModelTest(ModelInput):
    label: str = Field(default="测速", min_length=1, max_length=60)
    existing_id: str | None = None


# Carry a diagnostic across "test draft → save" without trusting client-supplied
# timings, persisting draft keys, or attaching it to a changed endpoint.
_recent: OrderedDict[tuple, dict] = OrderedDict()


def _test_key(uid: str, data: ModelInput, url: str, key: str) -> tuple:
    return uid, data.provider, url, data.model, data.reasoning_effort, hashlib.sha256(key.encode()).digest()


def _decrypt(row) -> str:
    try:
        return vault().decrypt(row["secret"]).decode() if row["secret"] else ""
    except (InvalidToken, ValueError):
        raise HTTPException(409, "保存的密钥不可用，请重新配置模型") from None


def owned(conn, uid: str, mid: str):
    row = conn.execute("SELECT * FROM models WHERE id=? AND owner=?", (mid, uid)).fetchone()
    if not row:
        raise HTTPException(404, "模型不存在")
    return row


def public(row):
    return {**{k: row[k] for k in ("id", "label", "model", "provider", "base_url", "revision")},
            "reasoning_effort": row["reasoning_effort"], "has_key": bool(row["secret"]),
            "last_test": json.loads(row["last_test"]) if row["last_test"] else None}


def selected(conn, uid: str):
    return conn.execute("SELECT active_model FROM users WHERE id=?", (uid,)).fetchone()[0]


def model_settings(uid: str, selection: str | None):
    """None uses the account default. An empty string requests offline mode."""
    settings = get_settings()
    with database() as conn:
        mid = selected(conn, uid) if selection is None else selection
        row = owned(conn, uid, mid) if mid else None
    if not row:
        # HTTP accounts never inherit the server operator's CLI credentials.
        return settings.model_copy(update={
            "model_provider": ModelProvider.OPENAI, "model_name": "offline",
            "model_base_url": "", "model_api_key": "", "reasoning_effort": "auto",
        }), "offline", None
    return settings.model_copy(update={
        "model_provider": ModelProvider(row["provider"]), "model_name": row["model"],
        "model_base_url": validate_endpoint(row["base_url"]), "model_api_key": _decrypt(row),
        "reasoning_effort": row["reasoning_effort"],
    }), row["revision"], public(row)


@router.get("")
def list_models(user: User):
    with database() as conn:
        models = [public(row) for row in conn.execute(
            "SELECT * FROM models WHERE owner=? ORDER BY created", (user.id,)
        )]
        return {"models": models, "default_id": selected(conn, user.id)}


def _check_reuse(row, url: str, provider: ModelProvider) -> None:
    if row["secret"] and (row["base_url"] != url or row["provider"] != provider.value):
        raise HTTPException(422, "更换接口地址或协议时请重新输入密钥")


def save(uid: str, data: ModelInput, mid: str | None):
    url = validate_endpoint(data.base_url)
    key = data.api_key.get_secret_value() if data.api_key else ""
    if key and not has_real_api_key(data.provider, key):
        raise HTTPException(422, "请替换示例 API Key")
    # Do not hold a SQLite write lock during DNS, or look up a foreign profile's destination.
    original = None
    if mid:
        with database() as conn:
            original = owned(conn, uid, mid)
            if not key:
                _check_reuse(original, url, data.provider)
    elif not key and data.provider != ModelProvider.HERMES:
        raise HTTPException(422, "请输入 API Key")
    if not original or original["base_url"] != url:
        check_new_endpoint(url)
    with database() as conn:
        conn.execute("BEGIN IMMEDIATE")
        previous = owned(conn, uid, mid) if mid else None
        secret = vault().encrypt(key.encode()) if key else None
        if previous and not key:
            # Recheck under the write lock in case another tab edited this profile.
            _check_reuse(previous, url, data.provider)
            secret = previous["secret"]
        if not secret and data.provider != ModelProvider.HERMES:
            raise HTTPException(422, "请输入 API Key")
        last_test = None
        if previous and not key and (
            previous["provider"], previous["base_url"], previous["model"], previous["reasoning_effort"]
        ) == (data.provider.value, url, data.model, data.reasoning_effort):
            last_test = previous["last_test"]
        credential = key or (_decrypt(previous) if secret else "")
        recent = _recent.get(_test_key(uid, data, url, credential))
        if recent and recent["checked_at"] > time.time() - 1800:
            last_test = json.dumps(recent)
        values = (data.label, data.provider.value, data.model, url, secret, new_id(),
                  data.reasoning_effort, last_test)
        try:
            if mid:
                conn.execute(
                    "UPDATE models SET label=?,provider=?,model=?,base_url=?,secret=?,revision=?, "
                    "reasoning_effort=?,last_test=? "
                    "WHERE id=? AND owner=?", (*values, mid, uid),
                )
            else:
                mid = new_id()
                conn.execute(
                    "INSERT INTO models(id,owner,label,provider,model,base_url,secret,revision,"
                    "reasoning_effort,last_test,created) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (mid, uid, *values, time.time_ns()),
                )
        except sqlite3.IntegrityError:
            raise HTTPException(409, "已有同名配置") from None
        if data.make_default or selected(conn, uid) is None:
            conn.execute("UPDATE users SET active_model=? WHERE id=?", (mid, uid))
        return public(owned(conn, uid, mid))


@router.post("", status_code=201)
def create_model(user: User, data: ModelInput):
    return save(user.id, data, None)


@router.put("/{mid}")
def edit_model(user: User, mid: str, data: ModelInput):
    return save(user.id, data, mid)


@router.put("/{mid}/default")
def set_default(user: User, mid: str):
    with database() as conn:
        conn.execute("BEGIN IMMEDIATE")
        owned(conn, user.id, mid)
        conn.execute("UPDATE users SET active_model=? WHERE id=?", (mid, user.id))
    return {"default_id": mid}


@router.delete("/{mid}")
def remove_model(user: User, mid: str):
    with database() as conn:
        conn.execute("BEGIN IMMEDIATE")
        owned(conn, user.id, mid)
        conn.execute("DELETE FROM models WHERE owner=? AND id=?", (user.id, mid))
        conn.execute(
            "UPDATE users SET active_model=(SELECT id FROM models WHERE owner=? ORDER BY created LIMIT 1) "
            "WHERE id=? AND active_model=?", (user.id, user.id, mid)
        )
    return {"ok": True}


def _resolve(uid: str, data: Discovery | ModelTest) -> tuple[Settings, str | None]:
    """No provider calls before validating ownership and the exact credential destination."""
    url = validate_endpoint(data.base_url)
    key = data.api_key.get_secret_value() if data.api_key else ""
    revision = None
    if data.existing_id:
        with database() as conn:
            row = owned(conn, uid, data.existing_id)
        if not key:
            _check_reuse(row, url, data.provider)
            key = _decrypt(row)
            if (isinstance(data, ModelTest) and url == row["base_url"]
                    and data.provider.value == row["provider"] and data.model == row["model"]
                    and data.reasoning_effort == row["reasoning_effort"]):
                revision = row["revision"]
    if not has_real_api_key(data.provider, key):
        raise HTTPException(422, "请填写有效的 API Key")
    return get_settings().model_copy(update={
        "model_provider": data.provider, "model_base_url": url, "model_api_key": key,
        "model_name": data.model if isinstance(data, ModelTest) else "",
        "reasoning_effort": data.reasoning_effort if isinstance(data, ModelTest) else "auto",
    }), revision


async def _call(operation, settings: Settings):
    try:
        return await operation(settings)
    except HTTPException:
        raise
    except (TimeoutError, httpx.TimeoutException):
        raise HTTPException(504, "模型接口响应超时，请稍后重试") from None
    except httpx.HTTPError:
        raise HTTPException(502, "无法连接模型服务，请检查网络与接口地址") from None
    except Exception:
        # SDK and JSON errors may contain the key, request or upstream response.
        raise HTTPException(502, "模型响应无法解析，请检查接口协议与地址") from None


@router.post("/discover")
async def discover_models(user: User, data: Discovery):
    settings, _ = _resolve(user.id, data)
    return await _call(diagnostics.discover, settings)


async def _connected_probe(request: Request, settings: Settings):
    """Close the upstream stream when a user stops a test or leaves the dialog."""
    job = asyncio.create_task(_call(diagnostics.probe, settings))
    try:
        while not job.done():
            finished, _ = await asyncio.wait({job}, timeout=0.2)
            if not finished and await request.is_disconnected():
                raise HTTPException(499, "测速已停止")
        return job.result()
    finally:
        if not job.done():
            job.cancel()
        await asyncio.gather(job, return_exceptions=True)


async def _test(request: Request, uid: str, data: ModelTest, settings: Settings, revision: str | None):
    failure = None
    try:
        report = await _connected_probe(request, settings)
    except HTTPException as exc:
        if exc.status_code == 499:
            raise
        report = {"ok": False, "error": exc.detail}
        failure = exc
    report["checked_at"] = time.time()
    if revision:
        with database() as conn:
            conn.execute(
                "UPDATE models SET last_test=? WHERE owner=? AND id=? AND revision=?",
                (json.dumps(report), uid, data.existing_id, revision),
            )
    key = _test_key(uid, data, settings.model_base_url, settings.model_api_key)
    _recent[key] = report
    _recent.move_to_end(key)
    while len(_recent) > 512:
        _recent.popitem(last=False)
    if failure:
        raise failure
    return report


@router.post("/test")
async def test_draft(request: Request, user: User, data: ModelTest):
    settings, revision = _resolve(user.id, data)
    return await _test(request, user.id, data, settings, revision)


@router.post("/{mid}/test")
async def test_connection(request: Request, user: User, mid: str):
    settings, revision, profile = model_settings(user.id, mid)
    return await _test(request, user.id, ModelTest(**profile, existing_id=mid), settings, revision)
