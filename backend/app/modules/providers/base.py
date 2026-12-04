"""Common AIProvider interface and standardized request/response/usage models."""

from typing import Literal, Protocol

from pydantic import BaseModel, Field

SUPPORTED_PROVIDERS = ("openai", "gemini", "anthropic", "openrouter")
ProviderName = Literal["openai", "gemini", "anthropic", "openrouter"]


class ProviderChatMessage(BaseModel):
    """Normalized chat message."""

    role: Literal["system", "user", "assistant"]
    content: str = Field(min_length=1)


class ProviderChatRequest(BaseModel):
    """Normalized chat completion request."""

    model: str = Field(min_length=1, max_length=128)
    messages: list[ProviderChatMessage] = Field(min_length=1)
    max_tokens: int | None = Field(default=None, ge=1)
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)


class TokenUsage(BaseModel):
    """Standardized token usage preserving provider-reported values without fabrication."""

    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_tokens: int | None = None
    total_tokens: int | None = None
    source: Literal["provider_reported", "missing"] = "missing"


class ProviderChatResponse(BaseModel):
    """Normalized chat completion response."""

    provider: str
    model: str
    content: str
    finish_reason: str | None = None
    usage: TokenUsage
    provider_request_id: str | None = None


class ProviderModelInfo(BaseModel):
    """Standardized model catalog entry (no pricing)."""

    provider: str
    model_id: str
    display_name: str | None = None
    context_window: int | None = None
    capabilities: list[str] = Field(default_factory=list)


class AIProvider(Protocol):
    """Protocol implemented by every isolated AI provider adapter."""

    provider_name: str

    async def chat_completion(
        self,
        api_key: str,
        request: ProviderChatRequest,
    ) -> ProviderChatResponse: ...

    async def list_models(self, api_key: str) -> list[ProviderModelInfo]: ...

    async def validate_credential(self, api_key: str) -> bool: ...
