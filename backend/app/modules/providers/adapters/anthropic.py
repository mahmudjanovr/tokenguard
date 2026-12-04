"""Anthropic provider adapter."""

from typing import Any

import httpx

from app.modules.providers.base import (
    ProviderChatRequest,
    ProviderChatResponse,
    ProviderModelInfo,
    TokenUsage,
)
from app.modules.providers.exceptions import (
    ProviderBadResponseError,
    ProviderInvalidRequestError,
)
from app.modules.providers.http import request_provider_json


def _opt_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _parse_anthropic_usage(raw_usage: Any) -> TokenUsage:
    if not isinstance(raw_usage, dict):
        return TokenUsage(source="missing")
    input_tokens = _opt_int(raw_usage.get("input_tokens"))
    output_tokens = _opt_int(raw_usage.get("output_tokens"))
    cached_tokens = _opt_int(raw_usage.get("cache_read_input_tokens"))
    if input_tokens is None and output_tokens is None and cached_tokens is None:
        return TokenUsage(source="missing")
    total_tokens = (
        input_tokens + output_tokens
        if input_tokens is not None and output_tokens is not None
        else None
    )
    return TokenUsage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_tokens=cached_tokens,
        total_tokens=total_tokens,
        source="provider_reported",
    )


class AnthropicAdapter:
    """Adapter for Anthropic Messages & Models REST API."""

    provider_name = "anthropic"
    _base_url = "https://api.anthropic.com/v1"
    _anthropic_version = "2023-06-01"

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._client = client

    def _headers(self, api_key: str) -> dict[str, str]:
        return {
            "x-api-key": api_key,
            "anthropic-version": self._anthropic_version,
            "Content-Type": "application/json",
        }

    async def chat_completion(
        self,
        api_key: str,
        request: ProviderChatRequest,
    ) -> ProviderChatResponse:
        system_chunks: list[str] = []
        messages: list[dict[str, str]] = []
        for msg in request.messages:
            if msg.role == "system":
                system_chunks.append(msg.content)
            else:
                messages.append({"role": msg.role, "content": msg.content})

        if not messages:
            raise ProviderInvalidRequestError(
                self.provider_name,
                "At least one non-system message is required",
            )

        body: dict[str, Any] = {
            "model": request.model,
            "messages": messages,
            "max_tokens": request.max_tokens if request.max_tokens is not None else 1024,
        }
        if system_chunks:
            body["system"] = "\n".join(system_chunks)
        if request.temperature is not None:
            body["temperature"] = request.temperature

        data = await request_provider_json(
            provider=self.provider_name,
            method="POST",
            url=f"{self._base_url}/messages",
            headers=self._headers(api_key),
            json_body=body,
            client=self._client,
        )
        content_blocks = data.get("content")
        if not isinstance(content_blocks, list) or not content_blocks:
            raise ProviderBadResponseError(self.provider_name, "Missing content blocks in response")
        text_chunks = [
            block["text"]
            for block in content_blocks
            if isinstance(block, dict)
            and block.get("type") in (None, "text")
            and isinstance(block.get("text"), str)
        ]
        if not text_chunks:
            raise ProviderBadResponseError(self.provider_name, "Missing text in content blocks")
        text = "".join(text_chunks)

        return ProviderChatResponse(
            provider=self.provider_name,
            model=str(data.get("model") or request.model),
            content=text,
            finish_reason=data.get("stop_reason"),
            usage=_parse_anthropic_usage(data.get("usage")),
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
                        display_name=(
                            item.get("display_name")
                            if isinstance(item.get("display_name"), str)
                            else item["id"]
                        ),
                        capabilities=["chat"],
                    )
                )
        return models

    async def validate_credential(self, api_key: str) -> bool:
        await self.list_models(api_key)
        return True
