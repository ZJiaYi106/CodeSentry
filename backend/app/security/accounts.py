"""Local account store and request-scoped identities for the workbench."""

from __future__ import annotations

import hashlib
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from cryptography.fernet import Fernet
from fastapi import HTTPException, Request, Response

from app.config import account_id, get_settings

COOKIE = "codesentry_session"
_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
 id TEXT PRIMARY KEY, name TEXT NOT NULL, login TEXT NOT NULL UNIQUE,
 password TEXT NOT NULL, active_model TEXT, created INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
 digest TEXT PRIMARY KEY, owner TEXT NOT NULL REFERENCES users(id), expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS projects (
 id TEXT PRIMARY KEY, owner TEXT NOT NULL REFERENCES users(id), name TEXT NOT NULL,
 created INTEGER NOT NULL, UNIQUE(owner, name)
);
CREATE TABLE IF NOT EXISTS models (
 id TEXT PRIMARY KEY, owner TEXT NOT NULL REFERENCES users(id), label TEXT NOT NULL,
 provider TEXT NOT NULL, model TEXT NOT NULL, base_url TEXT NOT NULL, secret BLOB,
 revision TEXT NOT NULL, created INTEGER NOT NULL,
 reasoning_effort TEXT NOT NULL DEFAULT 'auto', last_test TEXT, UNIQUE(owner, label)
);
CREATE TABLE IF NOT EXISTS task_checkpoints (
 owner TEXT NOT NULL REFERENCES users(id), id TEXT NOT NULL, updated REAL NOT NULL,
 metadata TEXT NOT NULL, payload TEXT NOT NULL,
 PRIMARY KEY(owner, id)
);
CREATE TABLE IF NOT EXISTS task_images (
 owner TEXT NOT NULL REFERENCES users(id), id TEXT NOT NULL, encrypted BLOB NOT NULL,
 PRIMARY KEY (owner, id)
);
CREATE TABLE IF NOT EXISTS task_history (
 owner TEXT NOT NULL REFERENCES users(id), id TEXT NOT NULL, finished REAL NOT NULL,
 metadata TEXT NOT NULL, payload TEXT NOT NULL, bytes INTEGER NOT NULL,
 PRIMARY KEY (owner, id)
);
CREATE INDEX IF NOT EXISTS history_owner ON task_history(owner, finished);
CREATE INDEX IF NOT EXISTS sessions_owners ON sessions(owner);
CREATE INDEX IF NOT EXISTS sessions_expiry ON sessions(expires);
"""


def new_id() -> str:
    return secrets.token_hex(16)


def data_dir() -> Path:
    return get_settings().codesentry_data_dir.expanduser().resolve()


def initialize() -> None:
    folder = data_dir()
    folder.mkdir(exist_ok=True, parents=True, mode=0o700)
    with database() as conn:
        conn.executescript(_SCHEMA)
        # Keep existing encrypted profiles and account defaults intact on upgrade.
        conn.execute("BEGIN IMMEDIATE")
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(models)")}
        if "reasoning_effort" not in columns:
            conn.execute("ALTER TABLE models ADD COLUMN reasoning_effort TEXT NOT NULL DEFAULT 'auto'")
        if "last_test" not in columns:
            conn.execute("ALTER TABLE models ADD COLUMN last_test TEXT")
    os.chmod(folder / "accounts.sqlite3", 0o600)


@contextmanager
def database():
    folder = data_dir()
    if not folder.is_dir():
        folder.mkdir(exist_ok=True, parents=True, mode=0o700)
    path = folder / "accounts.sqlite3"
    first = not path.exists()
    db = sqlite3.connect(path, timeout=5)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys=ON")
        if first:  # ASGI clients without a server lifespan
            os.chmod(path, 0o600)
            db.executescript(_SCHEMA)
        with db:
            yield db
    finally:
        db.close()


def vault() -> Fernet:
    path = data_dir() / "model.key"
    try:
        with path.open("xb") as f:
            os.fchmod(f.fileno(), 0o600)
            f.write(Fernet.generate_key())
    except FileExistsError:
        pass
    return Fernet(path.read_bytes())


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass(frozen=True)
class Account:
    id: str
    name: str
    session: str


def lookup(token_hash: str) -> Account | None:
    with database() as conn:
        row = conn.execute(
            "SELECT u.id, u.name FROM users u JOIN sessions s ON s.owner=u.id "
            "WHERE s.digest=? AND s.expires>?", (token_hash, time.time())
        ).fetchone()
    if row:
        return Account(row["id"], row["name"], token_hash)
    return None


def issue_session(conn, request: Request, response: Response, uid: str) -> None:
    settings = get_settings()
    token = secrets.token_urlsafe(32)
    ttl = settings.session_hours * 3600
    now = int(time.time())
    old = digest(request.cookies.get(COOKIE, ""))
    conn.execute("DELETE FROM sessions WHERE expires<=? OR digest=?", (now, old))
    conn.execute("INSERT INTO sessions VALUES (?,?,?)", (digest(token), uid, now + ttl))
    response.set_cookie(
        COOKIE, token, httponly=True, samesite="strict", secure=settings.session_secure,
        max_age=ttl, path="/api/v1",
    )


async def current_account(request: Request):
    token = request.cookies.get(COOKIE)
    account = lookup(digest(token)) if token else None
    if not account:
        raise HTTPException(401, "请先登录，或重新登录已过期的账号")
    # A stale browser tab must not act with another tab's newly issued cookie.
    expected = request.headers.get("x-codesentry-account")
    if expected and expected != account.id:
        raise HTTPException(401, "当前账号已切换，请重新打开工作台")
    mark = account_id.set(account.id)
    try:
        yield account
    finally:
        account_id.reset(mark)


def project_path(owner: str, project_id: str) -> Path:
    # Both components are generated by the server and read from the account database.
    return data_dir() / "projects" / owner / project_id


def find_project(owner: str, project_id: str | None = None) -> tuple[sqlite3.Row, Path]:
    with database() as conn:
        row = conn.execute(
            "SELECT * FROM projects WHERE owner=? AND (? IS NULL OR id=?) "
            "ORDER BY created, rowid LIMIT 1", (owner, project_id, project_id),
        ).fetchone()
    if not row:
        raise HTTPException(404, "项目不存在")
    root = project_path(owner, row["id"])
    if root.resolve() != root or not root.is_dir():
        raise HTTPException(404, "项目目录不可用")
    return row, root


def inside(root: Path, relative: str) -> Path:
    """Resolve a browser-supplied project-relative path, rejecting traversal and symlinks."""
    if (Path(relative).is_absolute() or ".." in Path(relative).parts
            or "\\" in relative or "\0" in relative):
        raise HTTPException(400, "请使用项目内的相对路径")
    path = root / relative
    if path.resolve() != path or not path.is_relative_to(root):
        raise HTTPException(400, "超出当前项目")
    return path
