"""Application configuration loaded from environment variables."""

from __future__ import annotations

from contextvars import ContextVar
from enum import Enum
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.security.permissions import RiskLevel  # canonical definition


class ModelProvider(str, Enum):
    OPENAI = "openai"
    ANTHROPIC = "anthropic"
    HERMES = "hermes"


ReasoningEffort = Literal["auto", "low", "medium", "high"]


# Resolve .env relative to the project root so it works whether the backend is
# launched from ./backend or from the repository root.
_PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    """All application settings, loaded from .env / environment."""

    model_config = SettingsConfigDict(
        env_file=[_PROJECT_ROOT / ".env", _PROJECT_ROOT / "backend" / ".env"],
        env_file_encoding="utf-8",
        case_sensitive=False,
    )

    # Keep account credentials and workspaces outside the served frontend.
    codesentry_data_dir: Path = Path.home() / ".codesentry"
    session_secure: bool = False
    session_hours: int = Field(default=168, ge=1, le=720)
    account_test_image: str = ""
    model_extra_origins: str = ""  # Exact operator-enabled loopback origins only.
    model_fake_ip_dns: bool = True  # Re-resolve proxy placeholders via HTTPS, never dial them.
    # Known providers can be saved offline. All connections still require a safe DNS result.
    model_allowed_origins: str = (
        "https://api.openai.com,https://api.anthropic.com,https://open.bigmodel.cn,"
        "https://api.z.ai,https://api.deepseek.com,https://openrouter.ai,"
        "https://api.moonshot.cn,https://api.moonshot.ai,https://dashscope.aliyuncs.com,"
        "https://dashscope-intl.aliyuncs.com,https://api.siliconflow.cn,"
        "https://generativelanguage.googleapis.com,https://api.minimax.chat,https://api.minimaxi.com"
    )

    # --- Model Provider ---
    model_provider: ModelProvider = ModelProvider.OPENAI
    model_name: str = "gpt-4o"
    model_base_url: str = "https://api.openai.com/v1"
    model_api_key: str = "sk-your-api-key-here"
    reasoning_effort: ReasoningEffort = "auto"

    # --- Agent Configuration ---
    max_iterations: int = Field(default=15, ge=1, le=100)
    context_compression_threshold_tokens: int = 8000
    agent_temperature: float = 0.1

    # --- Workspace Security ---
    workspace_root: Path = Path("/workspace")

    # --- Risk Approval ---
    auto_approve_risk_level: RiskLevel = RiskLevel.LOW

    # --- Database ---
    postgres_host: str = "postgres"
    postgres_port: int = 5432
    postgres_user: str = "codesentry"
    postgres_password: str = "codesentry_dev"
    postgres_db: str = "codesentry"

    @property
    def postgres_dsn(self) -> str:
        return (
            f"postgresql+asyncpg://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def postgres_dsn_sync(self) -> str:
        return (
            f"postgresql://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    # --- ChromaDB ---
    chroma_host: str = "chromadb"
    chroma_port: int = 8000
    chroma_embedding_enabled: bool = True
    hf_endpoint: str = ""  # e.g. https://hf-mirror.com for fast downloads in China

    # --- Redis ---
    redis_host: str = "redis"
    redis_port: int = 6379
    redis_password: str = ""

    @property
    def redis_dsn(self) -> str:
        if self.redis_password:
            return f"redis://:{self.redis_password}@{self.redis_host}:{self.redis_port}/0"
        return f"redis://{self.redis_host}:{self.redis_port}/0"

    # --- Prompt Cache ---
    prompt_cache_enabled: bool = True
    prompt_cache_ttl_seconds: int = 3600

    # --- Audit ---
    audit_log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    # --- Server ---
    backend_host: str = "127.0.0.1"
    backend_port: int = Field(default=8000, ge=1, le=65535)
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173,http://localhost:3000"
    task_retention_seconds: int = Field(default=604800, ge=1)
    task_history_limit: int = Field(default=100, ge=1)
    task_history_bytes: int = Field(default=64 * 1024 * 1024, ge=1)

    # --- Frontend ---
    vite_api_base_url: str = "http://localhost:8000"


# Overrides are copied into background tasks at creation, never into global settings.
task_settings: ContextVar[Settings | None] = ContextVar("task_settings", default=None)
account_id: ContextVar[str] = ContextVar("account_id", default="")
model_scope: ContextVar[str] = ContextVar("model_scope", default="")


# Singleton
_settings: Settings | None = None


def get_settings() -> Settings:
    """Return the cached Settings singleton, creating it on first call."""
    global _settings
    if scoped := task_settings.get():
        return scoped
    if _settings is None:
        _settings = Settings()
    return _settings
