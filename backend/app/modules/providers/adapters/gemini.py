"""Google Gemini provider adapter."""

import re
from typing import Any
from urllib.parse import quote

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

_VALID_GEMINI_MODEL_RE = re.compile(r"^[A-Za-z0-9._:-]+$")


def _opt_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _parse_gemini_usage(raw_usage: Any) -> TokenUsage:
    if not isinstance(raw_usage, dict):
        return TokenUsage(source="missing")
    input_tokens = _opt_int(raw_usage.get("promptTokenCount"))
    output_tokens = _opt_int(raw_usage.get("candidatesTokenCount"))
    cached_tokens = _opt_int(raw_usage.get("cachedContentTokenCount"))
    total_tokens = _opt_int(raw_usage.get("totalTokenCount"))
    if all(v is None for v in (input_tokens, output_tokens, cached_tokens, total_tokens)):
        return TokenUsage(source="missing")
    return TokenUsage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_tokens=cached_tokens,
        total_tokens=total_tokens,
        source="provider_reported",
    )


class GeminiAdapter:
    """Adapter for Google Gemini REST API (uses x-goog-api-key header, never URL query)."""

    provider_name = "gemini"
    _base_url = "https://generativelanguage.googleapis.com/v1beta"

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._client = client

    def _headers(self, api_key: str) -> dict[str, str]:
        return {
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
        }

    async def chat_completion(
        self,
        api_key: str,
        request: ProviderChatRequest,
    ) -> ProviderChatResponse:
        system_parts: list[dict[str, str]] = []
        contents: list[dict[str, Any]] = []
        for msg in request.messages:
            if msg.role == "system":
                system_parts.append({"text": msg.content})
            else:
                role = "model" if msg.role == "assistant" else "user"
                contents.append({"role": role, "parts": [{"text": msg.content}]})

        body: dict[str, Any] = {"contents": contents}
        if system_parts:
            body["systemInstruction"] = {"parts": system_parts}
        generation_config: dict[str, Any] = {}
        if request.max_tokens is not None:
            generation_config["maxOutputTokens"] = request.max_tokens
        if request.temperature is not None:
            generation_config["temperature"] = request.temperature
        if generation_config:
            body["generationConfig"] = generation_config

        if not _VALID_GEMINI_MODEL_RE.match(request.model) or ".." in request.model:
            raise ProviderInvalidRequestError(
                self.provider_name,
                "Invalid Gemini model identifier",
            )
        encoded_model = quote(request.model, safe="._:-")

        data = await request_provider_json(
            provider=self.provider_name,
            method="POST",
            url=f"{self._base_url}/models/{encoded_model}:generateContent",
            headers=self._headers(api_key),
            json_body=body,
            client=self._client,
        )
        candidates = data.get("candidates")
        if (
            not isinstance(candidates, list)
            or not candidates
            or not isinstance(candidates[0], dict)
        ):
            raise ProviderBadResponseError(self.provider_name, "Missing candidates in response")
        content_obj = candidates[0].get("content")
        parts = content_obj.get("parts") if isinstance(content_obj, dict) else None
        if not isinstance(parts, list) or not parts:
            raise ProviderBadResponseError(self.provider_name, "Missing candidate text parts")
        text_chunks = [
            part["text"]
            for part in parts
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        ]
        if not text_chunks:
            raise ProviderBadResponseError(self.provider_name, "Missing text in candidate parts")
        text = "".join(text_chunks)

        return ProviderChatResponse(
            provider=self.provider_name,
            model=request.model,
            content=text,
            finish_reason=candidates[0].get("finishReason"),
            usage=_parse_gemini_usage(data.get("usageMetadata")),
        )

    async def list_models(self, api_key: str) -> list[ProviderModelInfo]:
        data = await request_provider_json(
            provider=self.provider_name,
            method="GET",
            url=f"{self._base_url}/models",
            headers=self._headers(api_key),
            client=self._client,
        )
        raw_models = data.get("models")
        if not isinstance(raw_models, list):
            raise ProviderBadResponseError(self.provider_name, "Missing models list in response")
        models: list[ProviderModelInfo] = []
        for item in raw_models:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str):
                continue
            model_id = item["name"].removeprefix("models/")
            methods = item.get("supportedGenerationMethods")
            caps = [str(m) for m in methods] if isinstance(methods, list) else []
            models.append(
                ProviderModelInfo(
                    provider=self.provider_name,
                    model_id=model_id,
                    display_name=(
                        item.get("displayName")
                        if isinstance(item.get("displayName"), str)
                        else model_id
                    ),
                    context_window=_opt_int(item.get("inputTokenLimit")),
                    capabilities=caps,
                )
            )
        return models

    async def validate_credential(self, api_key: str) -> bool:
        await self.list_models(api_key)
        return True
