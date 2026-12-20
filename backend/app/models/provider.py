"""Model provider factory — unified interface over OpenAI, Anthropic, and Hermes.

No provider is hardcoded into business logic.  Switch via MODEL_PROVIDER env var.
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from contextvars import ContextVar

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from app.config import ModelProvider, Settings, get_settings, model_scope, task_settings
from app.models.options import anthropic_root, reasoning_model, reasoning_options
from app.models.transport import async_client, sync_client
from app.models.vision import task_images

logger = logging.getLogger(__name__)

# Each API task gets its own lazy client. This also isolates simultaneous
# requests using identical model IDs on different gateways.
_task_client: ContextVar[BaseChatModel | None] = ContextVar("task_client", default=None)

# Cache the model instance so we don't re-create on every call
_model: BaseChatModel | None = None
_model_provider: ModelProvider | None = None
_model_name: str | None = None
_model_effort: str | None = None


class ModelNotConfigured(ValueError):
    """The selected provider has no credentials, so use the offline workflow."""


@contextmanager
def use_model(settings: Settings, scope: str, images: tuple[str, ...] = ()):
    """Pin credentials, client and cache namespace for one invocation."""
    if images:
        settings = settings.model_copy(update={"prompt_cache_enabled": False})
    attachments = task_images.set(images)
    cfg = task_settings.set(settings)
    revision = model_scope.set(scope)
    client = _task_client.set(None)
    try:
        yield
    finally:
        task_images.reset(attachments)
        _task_client.reset(client)
        model_scope.reset(revision)
        task_settings.reset(cfg)


def invocation_error(exc: Exception) -> str:
    """Provider exceptions may contain credentials or SDK request details."""
    scoped = task_settings.get()
    if scoped and scoped.model_base_url and not isinstance(exc, ModelNotConfigured):
        code = getattr(exc, "status_code", None)
        if code in (401, 403):
            return "模型认证失败，请检查 API Key 和模型权限"
        if code == 429:
            return "模型请求受限，请检查可用额度或稍后重试"
        if isinstance(exc, TimeoutError):
            return "模型响应超时，请稍后重试"
        if isinstance(exc, RuntimeError) and exc.args == ("已达到任务的模型调用轮数上限",):
            return str(exc)
        if task_images.get() and code in (400, 413, 415, 422):
            return "模型拒绝了含图片的请求，请确认模型支持图片输入，或缩小图片后重试"
        if code in (400, 422) and scoped.reasoning_effort != "auto":
            return "模型拒绝请求参数，请将思考强度切换为自动后重试"
        return "模型调用失败，请检查模型 ID、接口地址及工具调用支持"
    return str(exc) or type(exc).__name__


def _create_openai_model() -> BaseChatModel:
    """Create a ChatOpenAI instance."""
    from langchain_openai import ChatOpenAI

    settings = get_settings()
    clients = {}
    if task_settings.get() is not None:
        clients = {"http_client": sync_client(settings), "http_async_client": async_client(settings),
                   "openai_proxy": ""}
    return ChatOpenAI(
        **clients,
        model=settings.model_name,
        base_url=settings.model_base_url,
        api_key=settings.model_api_key or "not-needed",
        temperature=1 if reasoning_model(settings) else settings.agent_temperature,
        **reasoning_options(settings),
        max_tokens=4096,
        request_timeout=120,
        max_retries=2,
    )


def _create_anthropic_model() -> BaseChatModel:
    """Create a ChatAnthropic instance."""
    if task_settings.get() is not None:
        from app.models.account_anthropic import AccountChatAnthropic as ChatAnthropic
    else:
        from langchain_anthropic import ChatAnthropic

    settings = get_settings()
    options = reasoning_options(settings)
    return ChatAnthropic(
        model=settings.model_name,
        base_url=anthropic_root(settings.model_base_url),
        api_key=settings.model_api_key,
        model_kwargs=options,
        max_tokens=8192 if options else 4096,
        timeout=120,
        max_retries=2,
    )


def _create_hermes_model() -> BaseChatModel:
    """Hermes shares the OpenAI protocol and may accept a placeholder key."""
    return _create_openai_model()


_FACTORIES = {
    ModelProvider.OPENAI: _create_openai_model,
    ModelProvider.ANTHROPIC: _create_anthropic_model,
    ModelProvider.HERMES: _create_hermes_model,
}

# Keys that clearly indicate "no real API key configured". For a cloud
# provider these would only make every LLM call hang until its timeout, so we
# fail fast and let agents fall back to the rule-based pipeline instead.
_PLACEHOLDER_KEYS = {"", "sk-your-api-key-here", "your-api-key-here", "not-needed"}


def has_real_api_key(provider: ModelProvider, key: str) -> bool:
    """True if the configured key is worth actually calling the LLM with."""
    if provider == ModelProvider.HERMES:
        # Local / OpenAI-compatible endpoints may not require a key.
        return True
    return key not in _PLACEHOLDER_KEYS


def get_model() -> BaseChatModel:
    """Return the configured chat model, creating it on first call.

    Re-creates the instance if MODEL_PROVIDER or MODEL_NAME has changed.

    Raises ValueError when a cloud provider is configured with a placeholder
    key — callers (planner/reflector/summarizer/sub-agents) treat this as a
    signal to use their rule-based fallback instead of hanging on the network.
    """
    global _model, _model_provider, _model_name, _model_effort

    settings = get_settings()
    if not has_real_api_key(settings.model_provider, settings.model_api_key):
        raise ModelNotConfigured(
            f"MODEL_API_KEY is not configured for provider "
            f"'{settings.model_provider.value}'. Set a real key in .env, or "
            f"run without an LLM (agents use the rule-based fallback)."
        )
    if task_settings.get() is not None:
        client = _task_client.get()
        if client is None:
            client = _FACTORIES[settings.model_provider]()
            _task_client.set(client)
        return client
    if (
        _model is None
        or _model_provider != settings.model_provider
        or _model_name != settings.model_name
        or _model_effort != settings.reasoning_effort
    ):
        factory = _FACTORIES.get(settings.model_provider)
        if factory is None:
            raise ValueError(
                f"Unknown MODEL_PROVIDER '{settings.model_provider.value}'. "
                f"Choose from: {[p.value for p in ModelProvider]}"
            )
        logger.info(
            "Creating model: provider=%s model=%s",
            settings.model_provider.value,
            settings.model_name,
        )
        _model = factory()
        _model_provider = settings.model_provider
        _model_name = settings.model_name
        _model_effort = settings.reasoning_effort

    return _model


def reset_model_cache() -> None:
    """Clear the cached model instance (useful for testing)."""
    global _model, _model_provider, _model_name, _model_effort
    _model = None
    _model_provider = None
    _model_name = None
    _model_effort = None


# ── Message helpers ────────────────────────────────────────

def msg_system(content: str) -> SystemMessage:
    return SystemMessage(content=content)


def msg_human(content: str) -> HumanMessage:
    return HumanMessage(content=content)


def msg_ai(content: str) -> AIMessage:
    return AIMessage(content=content)
