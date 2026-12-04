"""OpenAI provider adapter."""

from typing import Any

import httpx

from app.modules.providers.base import (
    ProviderChatRequest,
    ProviderChatResponse,
    ProviderModelInfo,
    TokenUsage,
)
from app.modules.providers.exceptions import ProviderBadResponseError
from app.modules.providers.http import request_provider_json


def _opt_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _parse_openai_usage(raw_usage: Any) -> TokenUsage:
    if not isinstance(raw_usage, dict):
        return TokenUsage(source="missing")
    input_tokens = _opt_int(raw_usage.get("prompt_tokens"))
    output_tokens = _opt_int(raw_usage.get("completion_tokens"))
    total_tokens = _opt_int(raw_usage.get("total_tokens"))
    details = raw_usage.get("prompt_tokens_details")
    cached_tokens = _opt_int(details.get("cached_tokens")) if isinstance(details, dict) else None
    if all(v is None for v in (input_tokens, output_tokens, cached_tokens, total_tokens)):
        return TokenUsage(source="missing")
    return TokenUsage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_tokens=cached_tokens,
        total_tokens=total_tokens,
        source="provider_reported",
    )


class OpenAIAdapter:
    """Adapter for OpenAI REST API."""

    provider_name = "openai"
    _base_url = "https://api.openai.com/v1"

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._client = client

    def _headers(self, api_key: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

    async def chat_completion(
        self,
        api_key: str,
        request: ProviderChatRequest,
    ) -> ProviderChatResponse:
        body: dict[str, Any] = {
            "model": request.model,
            "messages": [{"role": m.role, "content": m.content} for m in request.messages],
        }
        if request.max_tokens is not None:
            body["max_tokens"] = request.max_tokens
        if request.temperature is not None:
            body["temperature"] = request.temperature

        data = await request_provider_json(
            provider=self.provider_name,
            method="POST",
            url=f"{self._base_url}/chat/completions",
            headers=self._headers(api_key),
            json_body=body,
            client=self._client,
        )
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise ProviderBadResponseError(self.provider_name, "Missing choices in response")
        message = choices[0].get("message")
        if not isinstance(message, dict) or not isinstance(message.get("content"), str):
            raise ProviderBadResponseError(self.provider_name, "Missing message content")

        return ProviderChatResponse(
            provider=self.provider_name,
            model=str(data.get("model") or request.model),
            content=message["content"],
            finish_reason=choices[0].get("finish_reason"),
            usage=_parse_openai_usage(data.get("usage")),
            provider_request_id=data.get("id") if isinstance(data.get("id"), str) else None,
        )

    async def list_models(self, api_key: str) -> list[ProviderModelInfo]:
        data = await request_provider_json(
            provider=self.provider_name,
            method="GET",
            url=f"{self._base_url}/models",
            headers=self._headers(api_key),
            client=self._client,
        )
        raw_models = data.get("data")
        if not isinstance(raw_models, list):
            raise ProviderBadResponseError(self.provider_name, "Missing model list in response")
        models: list[ProviderModelInfo] = []
        for item in raw_models:
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                models.append(
                    ProviderModelInfo(
                        provider=self.provider_name,
                        model_id=item["id"],
                        display_name=item["id"],
                        context_window=_opt_int(item.get("context_window")),
                        capabilities=["chat"],
                    )
                )
        return models

    async def validate_credential(self, api_key: str) -> bool:
        await self.list_models(api_key)
        return True
