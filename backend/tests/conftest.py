"""Local, per-test service state. Never load a developer's .env or use a live store."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient

from app import config as app_config
from app import db
from app.audit import logger as audit
from app.memory import long_term
from app.models import cache, provider


def _offline_settings(workspace: Path) -> app_config.Settings:
    # Explicit field defaults also override variables inherited from the shell.
    values = {name: field.default for name, field in app_config.Settings.model_fields.items()}
    values.update(
        workspace_root=workspace,
        codesentry_data_dir=workspace.parent / (workspace.name + "-private"),
        model_base_url="https://model.invalid",
        model_api_key="not-needed",
        chroma_embedding_enabled=False,
        redis_host="redis.invalid",
        postgres_host="postgres.invalid",
        chroma_host="chroma.invalid",
    )
    return app_config.Settings(_env_file=None, **values)


def pytest_configure(config):
    # app.main builds its ASGI app while pytest is still collecting test modules.
    patch = pytest.MonkeyPatch()
    config.add_cleanup(patch.undo)
    patch.setattr(app_config, "_settings", _offline_settings(Path.cwd()))
    patch.setenv("LANGSMITH_TRACING", "false")
    patch.setenv("LANGCHAIN_TRACING_V2", "false")
    patch.setenv("ANONYMIZED_TELEMETRY", "false")


@pytest.fixture
def temp_workspace(tmp_path: Path) -> Path:
    return tmp_path


@pytest.fixture
def test_settings(temp_workspace: Path) -> app_config.Settings:
    return _offline_settings(temp_workspace)


@pytest.fixture(autouse=True)
def isolated_services(monkeypatch, test_settings):
    # Nested workspace tests must resolve pytest in the running virtualenv.
    monkeypatch.setenv("PATH", str(Path(sys.executable).parent), prepend=os.pathsep)
    monkeypatch.setattr(app_config, "_settings", test_settings)
    monkeypatch.setattr(long_term, "_client", None)
    monkeypatch.setattr(long_term, "_fallback_memory", [])
    monkeypatch.setattr(long_term, "_get_chroma_client", Mock(
        side_effect=AssertionError("Use an explicitly isolated Chroma client in tests")
    ))
    monkeypatch.setattr(cache, "_get_redis", AsyncMock(return_value=None))
    monkeypatch.setattr(cache, "_memory_cache", {})
    monkeypatch.setattr(db, "_engine", None)
    monkeypatch.setattr(db, "_sessionmaker", None)
    monkeypatch.setattr(db, "initialized", False)
    monkeypatch.setattr(db, "create_async_engine", Mock(side_effect=ConnectionError("offline test")))
    monkeypatch.setattr(audit, "_in_memory_log", [])
    monkeypatch.setattr(audit, "_pending_writes", set())
    provider.reset_model_cache()
    yield
    provider.reset_model_cache()


@pytest.fixture
def client():
    from app.main import create_app

    with TestClient(create_app()) as api:
        yield api
