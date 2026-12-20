"""Inject the same per-account HTTP policy into both Anthropic SDK clients."""

import anthropic
from langchain_anthropic import ChatAnthropic
from pydantic import model_validator

from app.config import get_settings
from app.models.transport import async_client, sync_client


class AccountChatAnthropic(ChatAnthropic):
    # langchain-anthropic 0.2.4 constructs its clients in this validator and
    # does not expose http_client arguments like ChatOpenAI does.
    @model_validator(mode="after")
    def post_init(self):
        settings = get_settings()
        params = dict(api_key=self.anthropic_api_key.get_secret_value(), base_url=self.anthropic_api_url,
                      timeout=self.default_request_timeout, max_retries=self.max_retries)
        self._client = anthropic.Client(http_client=sync_client(settings), **params)
        self._async_client = anthropic.AsyncClient(http_client=async_client(settings), **params)
        return self
