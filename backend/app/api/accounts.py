"""Session management and private project imports."""

from __future__ import annotations

import asyncio
import shutil
import sqlite3
import time
import unicodedata
from collections import OrderedDict
from pathlib import Path
from typing import Annotated

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field, SecretStr, field_validator

from app.security.accounts import (
    COOKIE, Account, current_account, database, find_project, inside,
    digest, issue_session, lookup, new_id, project_path,
)

router = APIRouter(prefix="/api/v1")
User = Annotated[Account, Depends(current_account)]
hasher = PasswordHasher(time_cost=3, memory_cost=32768, parallelism=1)
_dummy = hasher.hash(new_id())
_login_attempts: OrderedDict[tuple[str, str], list[float]] = OrderedDict()
_SKIP = {".git", ".svn", "node_modules", "venv", ".venv", "__pycache__", ".next", "dist"}


class Credentials(BaseModel):
    username: str
    password: SecretStr

    @field_validator("username")
    @classmethod
    def username_rule(cls, value):
        name = unicodedata.normalize("NFKC", value).strip()
        if not 2 <= len(name) <= 40 or not all(c.isalnum() or c in "_.-@" for c in name):
            raise ValueError("用户名需为 2 至 40 个字母、数字、汉字或 _ . - @")
        return name

    @field_validator("password")
    @classmethod
    def password_rule(cls, value):
        if not 8 <= len(value.get_secret_value()) <= 128:
            raise ValueError("密码长度应为 8 至 128 位")
        return value


def add_project(conn, owner: str, name: str):
    pid = new_id()
    try:
        conn.execute("INSERT INTO projects VALUES(?,?,?,?)", (pid, owner, name, time.time_ns()))
    except sqlite3.IntegrityError:
        raise HTTPException(409, "已有同名项目") from None
    root = project_path(owner, pid)
    root.mkdir(parents=True, mode=0o700)
    return pid, root


@router.post("/auth/register", status_code=201)
async def register(data: Credentials, request: Request, response: Response):
    uid = new_id()
    password = await asyncio.to_thread(hasher.hash, data.password.get_secret_value())
    with database() as conn:
        try:
            conn.execute(
                "INSERT INTO users VALUES(?,?,?,?,NULL,?)",
                (uid, data.username, data.username.casefold(), password, int(time.time())),
            )
        except sqlite3.IntegrityError:
            raise HTTPException(409, "该用户名已注册") from None
        add_project(conn, uid, "我的项目")
        issue_session(conn, request, response, uid)
    return {"id": uid, "username": data.username}


@router.post("/auth/login")
async def login(data: Credentials, request: Request, response: Response):
    name = data.username.casefold()
    key = (request.client.host if request.client else "", name)
    now = time.monotonic()
    recent = [t for t in _login_attempts.get(key, []) if t > now - 60]
    if len(recent) >= 8:
        raise HTTPException(429, "尝试次数过多，请一分钟后再试")
    _login_attempts[key] = recent + [now]
    _login_attempts.move_to_end(key)
    if len(_login_attempts) > 1000:
        _login_attempts.popitem(last=False)
    with database() as conn:
        row = conn.execute("SELECT * FROM users WHERE login=?", (name,)).fetchone()
    try:
        valid = await asyncio.to_thread(
            hasher.verify, row["password"] if row else _dummy, data.password.get_secret_value()
        )
    except VerificationError:
        valid = False
    if not valid or not row:
        raise HTTPException(401, "用户名或密码不正确")
    _login_attempts.pop(key, None)
    with database() as conn:
        issue_session(conn, request, response, row["id"])
    return {"id": row["id"], "username": row["name"]}


@router.get("/auth/session")
async def session(request: Request):
    token = request.cookies.get(COOKIE)
    user = lookup(digest(token)) if token else None
    return {"id": user.id, "username": user.name} if user else None


@router.get("/auth/me")
async def me(user: User):
    return {"id": user.id, "username": user.name}


@router.post("/auth/logout")
async def logout(user: User, response: Response):
    with database() as conn:
        conn.execute("DELETE FROM sessions WHERE digest=?", (user.session,))
    response.delete_cookie(COOKIE, path="/api/v1", httponly=True, samesite="strict")
    return {"ok": True}


class SourceFile(BaseModel):
    path: str = Field(min_length=1, max_length=500)
    content: str = Field(max_length=1_000_000)


class ProjectInput(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    files: list[SourceFile] = Field(default_factory=list, max_length=1000)


def write_files(root: Path, files: list[SourceFile]) -> None:
    total = 0
    for item in files:
        path = inside(root, item.path)
        parts = path.relative_to(root).parts
        if (not parts or any(p.lower() in _SKIP or p.lower().startswith(".env") for p in parts)
                or path.suffix.lower() in (".pem", ".key") or "\0" in item.content):
            raise HTTPException(400, "请移除密钥、环境配置、二进制或依赖文件")
        data = item.content.encode()
        total += len(data)
        if total > 12 * 1024 * 1024 or len(data) > 1_000_000:
            raise HTTPException(413, "项目最多 12 MiB，单个文本文件不超过 1 MB")
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as out:
            out.write(data)


def create_project(owner: str, data: ProjectInput):
    name = data.name.strip()
    if not name or "/" in name or "\\" in name:
        raise HTTPException(422, "请输入项目名称")
    root = None
    try:
        with database() as conn:
            pid, root = add_project(conn, owner, name)
            write_files(root, data.files)
        return {"id": pid, "name": name}
    except (HTTPException, OSError, ValueError) as exc:
        if root:
            shutil.rmtree(root, ignore_errors=True)
        if isinstance(exc, HTTPException):
            raise
        raise HTTPException(400, "文件名重复或文件路径无效") from None


@router.get("/projects")
def projects(user: User):
    with database() as conn:
        return [dict(row) for row in conn.execute(
            "SELECT id, name FROM projects WHERE owner=? ORDER BY created", (user.id,)
        )]


@router.post("/projects", status_code=201)
def new_project(user: User, data: ProjectInput):
    return create_project(user.id, data)


@router.get("/projects/{project_id}/files")
def files(user: User, project_id: str):
    _, root = find_project(user.id, project_id)
    return [
        str(path.relative_to(root))
        for path in sorted(root.rglob("*"))
        if path.is_file() and path.resolve() == path
    ]


@router.get("/projects/{project_id}/file")
def file_content(user: User, project_id: str, path: str):
    _, root = find_project(user.id, project_id)
    file = inside(root, path)
    if not file.is_file():
        raise HTTPException(404, "文件不存在")
    if file.stat().st_size > 2_000_000:
        raise HTTPException(413, "文件过大，无法预览")
    return {"path": path, "content": file.read_text(encoding="utf8", errors="replace")}


@router.get("/browse")
def browse(user: User, project_id: str | None = None, path: str = ""):
    _, root = find_project(user.id, project_id)
    folder = inside(root, path)
    if not folder.is_dir():
        raise HTTPException(400, "目录不存在")
    def relative(p):
        return str(p.relative_to(root)) if p != root else ""
    return {
        "path": relative(folder), "parent": relative(folder.parent) if folder != root else None,
        "entries": [{"type": "dir", "name": p.name, "path": relative(p)}
                    for p in sorted(folder.iterdir()) if p.is_dir() and not p.is_symlink()],
    }
