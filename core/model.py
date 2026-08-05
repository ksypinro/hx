"""Build the configured ModelClient. One call, no retries, no caching.

M4 adds an error taxonomy, cache breakpoints, and per-subtask routing -- all
of which land here and in providers.py, never in the loop.
"""
from __future__ import annotations

from . import config
from .protocol import ModelClient
from .providers import AnthropicMessagesClient, OpenAIChatClient


def build(provider: str | None = None, model: str | None = None,
          max_tokens: int = 4096) -> ModelClient:
    provider = (provider or config.PROVIDER).strip().lower()
    model = model or config.MODEL
    key = config.require_key(provider)

    if provider == "openrouter":
        return OpenAIChatClient(
            model=model, api_key=key, max_tokens=max_tokens,
            base_url=config.OPENROUTER_BASE_URL,
            # Optional OpenRouter attribution; harmless to leave in.
            headers={"HTTP-Referer": config.APP_URL,
                     "X-Title": config.APP_TITLE},
        )
    if provider == "openai":
        return OpenAIChatClient(model=model, api_key=key, max_tokens=max_tokens)
    if provider == "anthropic":
        return AnthropicMessagesClient(model=model, api_key=key,
                                       max_tokens=max_tokens)
    raise SystemExit(f"Unknown HX_PROVIDER={provider!r}")
