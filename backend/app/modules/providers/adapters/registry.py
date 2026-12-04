"""Factory/registry for resolving isolated AI provider adapters."""

import httpx

from app.modules.providers.adapters.anthropic import AnthropicAdapter
from app.modules.providers.adapters.gemini import GeminiAdapter
from app.modules.providers.adapters.openai import OpenAIAdapter
from app.modules.providers.adapters.openrouter import OpenRouterAdapter
from app.modules.providers.base import AIProvider


def get_provider_adapter(
    provider: str,
    *,
    client: httpx.AsyncClient | None = None,
) -> AIProvider:
    """Instantiate the isolated adapter for a supported provider."""
    adapter_type = type[OpenAIAdapter | GeminiAdapter | AnthropicAdapter | OpenRouterAdapter]
    adapters: dict[str, adapter_type] = {
        "openai": OpenAIAdapter,
        "gemini": GeminiAdapter,
        "anthropic": AnthropicAdapter,
        "openrouter": OpenRouterAdapter,
    }
    adapter_cls = adapters.get(provider.lower())
    if adapter_cls is None:
        raise ValueError(f"Unsupported provider: {provider}")
    return adapter_cls(client=client)
