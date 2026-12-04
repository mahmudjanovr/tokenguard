"""Mocked HTTP tests for OpenAI, Gemini, Anthropic, and OpenRouter adapters."""

import json

import httpx
import pytest

from app.modules.providers.adapters.registry import get_provider_adapter
from app.modules.providers.base import ProviderChatMessage, ProviderChatRequest
from app.modules.providers.exceptions import (
    ProviderAuthError,
    ProviderBadResponseError,
    ProviderError,
    ProviderInvalidRequestError,
    ProviderRateLimitError,
    ProviderTimeoutError,
)


def _mock_client(handler: object) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))  # type: ignore[arg-type]


async def test_openai_adapter_chat_usage_and_models() -> None:
    """OpenAI adapter normalizes chat response, cached tokens, missing usage, and models."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == "Bearer sk-test-openai"
        if request.url.path.endswith("/chat/completions"):
            return httpx.Response(
                200,
                json={
                    "id": "chatcmpl-123",
                    "model": "gpt-4o-mini",
                    "choices": [
                        {"message": {"content": "Hello!"}, "finish_reason": "stop"}
                    ],
                    "usage": {
                        "prompt_tokens": 12,
                        "completion_tokens": 5,
                        "total_tokens": 17,
                        "prompt_tokens_details": {"cached_tokens": 4},
                    },
                },
            )
        return httpx.Response(200, json={"data": [{"id": "gpt-4o-mini"}]})

    async with _mock_client(handler) as client:
        adapter = get_provider_adapter("openai", client=client)
        res = await adapter.chat_completion(
            "sk-test-openai",
            ProviderChatRequest(
                model="gpt-4o-mini",
                messages=[ProviderChatMessage(role="user", content="Hi")],
            ),
        )
        assert res.content == "Hello!"
        assert res.usage.source == "provider_reported"
        assert res.usage.input_tokens == 12
        assert res.usage.output_tokens == 5
        assert res.usage.cached_tokens == 4
        assert res.usage.total_tokens == 17

        models = await adapter.list_models("sk-test-openai")
        assert [m.model_id for m in models] == ["gpt-4o-mini"]
        assert await adapter.validate_credential("sk-test-openai") is True


async def test_gemini_adapter_header_auth_and_usage() -> None:
    """Gemini adapter uses x-goog-api-key header and normalizes usageMetadata."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["x-goog-api-key"] == "gm-test-key"
        assert "key=" not in str(request.url)
        if request.url.path.endswith(":generateContent"):
            body = json.loads(request.content)
            assert "systemInstruction" in body
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {"parts": [{"text": "Gemini reply"}]},
                            "finishReason": "STOP",
                        }
                    ],
                    "usageMetadata": {
                        "promptTokenCount": 20,
                        "candidatesTokenCount": 8,
                        "cachedContentTokenCount": 5,
                        "totalTokenCount": 28,
                    },
                },
            )
        return httpx.Response(
            200,
            json={
                "models": [
                    {
                        "name": "models/gemini-2.5-flash",
                        "displayName": "Gemini 2.5 Flash",
                        "inputTokenLimit": 1000000,
                        "supportedGenerationMethods": ["generateContent"],
                    }
                ]
            },
        )

    async with _mock_client(handler) as client:
        adapter = get_provider_adapter("gemini", client=client)
        res = await adapter.chat_completion(
            "gm-test-key",
            ProviderChatRequest(
                model="gemini-2.5-flash",
                messages=[
                    ProviderChatMessage(role="system", content="Be concise"),
                    ProviderChatMessage(role="user", content="Hi"),
                ],
            ),
        )
        assert res.content == "Gemini reply"
        assert res.usage.cached_tokens == 5
        assert res.usage.total_tokens == 28

        models = await adapter.list_models("gm-test-key")
        assert models[0].model_id == "gemini-2.5-flash"
        assert models[0].context_window == 1000000


async def test_anthropic_adapter_chat_and_missing_usage() -> None:
    """Anthropic adapter preserves missing usage without fabricating token counts."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["x-api-key"] == "ant-test-key"
        assert request.headers["anthropic-version"] == "2023-06-01"
        if request.url.path.endswith("/messages"):
            return httpx.Response(
                200,
                json={
                    "id": "msg_1",
                    "model": "claude-sonnet-4-20250514",
                    "content": [{"type": "text", "text": "Claude reply"}],
                    "stop_reason": "end_turn",
                },
            )
        return httpx.Response(
            200,
            json={"data": [{"id": "claude-sonnet-4-20250514", "display_name": "Claude Sonnet 4"}]},
        )

    async with _mock_client(handler) as client:
        adapter = get_provider_adapter("anthropic", client=client)
        res = await adapter.chat_completion(
            "ant-test-key",
            ProviderChatRequest(
                model="claude-sonnet-4-20250514",
                messages=[ProviderChatMessage(role="user", content="Hi")],
            ),
        )
        assert res.content == "Claude reply"
        assert res.usage.source == "missing"
        assert res.usage.input_tokens is None
        assert res.usage.total_tokens is None

        models = await adapter.list_models("ant-test-key")
        assert models[0].model_id == "claude-sonnet-4-20250514"


async def test_openrouter_adapter_models_and_chat() -> None:
    """OpenRouter adapter normalizes context_length and chat completion."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/chat/completions"):
            return httpx.Response(
                200,
                json={
                    "id": "or-1",
                    "model": "openai/gpt-4o-mini",
                    "choices": [{"message": {"content": "OR reply"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
                },
            )
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "openai/gpt-4o-mini",
                        "name": "GPT-4o Mini",
                        "context_length": 128000,
                        "architecture": {"modality": "text+image->text"},
                    }
                ]
            },
        )

    async with _mock_client(handler) as client:
        adapter = get_provider_adapter("openrouter", client=client)
        res = await adapter.chat_completion(
            "or-test-key",
            ProviderChatRequest(
                model="openai/gpt-4o-mini",
                messages=[ProviderChatMessage(role="user", content="Hi")],
            ),
        )
        assert res.content == "OR reply"
        assert res.usage.total_tokens == 5

        models = await adapter.list_models("or-test-key")
        assert models[0].context_window == 128000
        assert models[0].capabilities == ["text+image->text"]


async def test_provider_errors_timeouts_and_malformed_responses() -> None:
    """HTTP error codes, timeouts, and malformed JSON map to normalized ProviderError types."""
    req = ProviderChatRequest(
        model="gpt-4o-mini",
        messages=[ProviderChatMessage(role="user", content="Hi")],
    )

    for status_code, exc_type in [
        (401, ProviderAuthError),
        (429, ProviderRateLimitError),
        (400, ProviderInvalidRequestError),
        (500, ProviderError),
    ]:
        def err_handler(_r: httpx.Request, code: int = status_code) -> httpx.Response:
            return httpx.Response(code, json={"error": {"message": "upstream failure"}})

        async with _mock_client(err_handler) as client:
            adapter = get_provider_adapter("openai", client=client)
            with pytest.raises(exc_type):
                await adapter.chat_completion("sk-test", req)

    def bad_json_handler(_r: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"not-json")

    async with _mock_client(bad_json_handler) as client:
        adapter = get_provider_adapter("openai", client=client)
        with pytest.raises(ProviderBadResponseError):
            await adapter.chat_completion("sk-test", req)

    def missing_choices_handler(_r: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"unexpected": True})

    async with _mock_client(missing_choices_handler) as client:
        adapter = get_provider_adapter("openai", client=client)
        with pytest.raises(ProviderBadResponseError):
            await adapter.chat_completion("sk-test", req)

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    async with _mock_client(timeout_handler) as client:
        adapter = get_provider_adapter("openai", client=client)
        with pytest.raises(ProviderTimeoutError):
            await adapter.chat_completion("sk-test", req)


async def test_upstream_error_secret_redaction() -> None:
    """Upstream error messages containing API key fragments are scrubbed."""
    req = ProviderChatRequest(
        model="gpt-4o-mini",
        messages=[ProviderChatMessage(role="user", content="Hi")],
    )

    def leak_handler(_r: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            json={
                "error": {
                    "message": (
                        "Incorrect API key provided: sk-proj-secret123456 "
                        "and AIzaSyDummyKey1234567890"
                    )
                }
            },
        )

    async with _mock_client(leak_handler) as client:
        adapter = get_provider_adapter("openai", client=client)
        with pytest.raises(ProviderAuthError) as exc_info:
            await adapter.chat_completion("sk-proj-secret123456", req)
        msg = exc_info.value.message
        assert "sk-proj-secret123456" not in msg
        assert "AIzaSyDummyKey1234567890" not in msg
        assert "[REDACTED]" in msg


async def test_malformed_and_boolean_usage_payloads() -> None:
    """Non-int and boolean token counts are ignored and never fabricated as integers."""

    def handler(_r: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                "usage": {
                    "prompt_tokens": True,
                    "completion_tokens": "42",
                    "total_tokens": False,
                },
            },
        )

    async with _mock_client(handler) as client:
        adapter = get_provider_adapter("openai", client=client)
        res = await adapter.chat_completion(
            "sk-test",
            ProviderChatRequest(
                model="gpt-4o-mini",
                messages=[ProviderChatMessage(role="user", content="Hi")],
            ),
        )
        assert res.usage.source == "missing"
        assert res.usage.input_tokens is None
        assert res.usage.output_tokens is None
        assert res.usage.total_tokens is None


async def test_gemini_multi_part_and_invalid_model_id() -> None:
    """Gemini joins multiple text parts and rejects invalid model identifiers."""

    def handler(_r: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {"parts": [{"text": "Hello "}, {"text": "world"}]},
                        "finishReason": "STOP",
                    }
                ]
            },
        )

    async with _mock_client(handler) as client:
        adapter = get_provider_adapter("gemini", client=client)
        res = await adapter.chat_completion(
            "gm-key",
            ProviderChatRequest(
                model="gemini-2.5-flash",
                messages=[ProviderChatMessage(role="user", content="Hi")],
            ),
        )
        assert res.content == "Hello world"

        for bad_model in ("../secret", "models/gemini-2.5-flash", "gemini?key=x"):
            with pytest.raises(ProviderInvalidRequestError):
                await adapter.chat_completion(
                    "gm-key",
                    ProviderChatRequest(
                        model=bad_model,
                        messages=[ProviderChatMessage(role="user", content="Hi")],
                    ),
                )


async def test_anthropic_multi_block_and_system_only_rejection() -> None:
    """Anthropic joins text blocks, skips non-text blocks, and rejects system-only requests."""

    def handler(_r: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "msg_2",
                "model": "claude-sonnet-4-20250514",
                "content": [
                    {"type": "thinking", "thinking": "..."},
                    {"type": "text", "text": "Part 1 "},
                    {"type": "text", "text": "Part 2"},
                ],
                "stop_reason": "end_turn",
            },
        )

    async with _mock_client(handler) as client:
        adapter = get_provider_adapter("anthropic", client=client)
        res = await adapter.chat_completion(
            "ant-key",
            ProviderChatRequest(
                model="claude-sonnet-4-20250514",
                messages=[ProviderChatMessage(role="user", content="Hi")],
            ),
        )
        assert res.content == "Part 1 Part 2"

        with pytest.raises(ProviderInvalidRequestError):
            await adapter.chat_completion(
                "ant-key",
                ProviderChatRequest(
                    model="claude-sonnet-4-20250514",
                    messages=[ProviderChatMessage(role="system", content="Only system")],
                ),
            )


async def test_all_adapters_error_and_timeout_mapping() -> None:
    """Gemini, Anthropic, and OpenRouter map auth, rate-limit, and timeout errors uniformly."""
    req = ProviderChatRequest(
        model="test-model",
        messages=[ProviderChatMessage(role="user", content="Hi")],
    )
    for provider in ("gemini", "anthropic", "openrouter"):
        def auth_handler(_r: httpx.Request) -> httpx.Response:
            return httpx.Response(401, json={"error": {"message": "bad key"}})

        async with _mock_client(auth_handler) as client:
            adapter = get_provider_adapter(provider, client=client)
            with pytest.raises(ProviderAuthError):
                await adapter.chat_completion("k", req)

        def rl_handler(_r: httpx.Request) -> httpx.Response:
            return httpx.Response(429, json={"error": {"message": "rate limited"}})

        async with _mock_client(rl_handler) as client:
            adapter = get_provider_adapter(provider, client=client)
            with pytest.raises(ProviderRateLimitError):
                await adapter.chat_completion("k", req)

        def to_handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("timeout", request=request)

        async with _mock_client(to_handler) as client:
            adapter = get_provider_adapter(provider, client=client)
            with pytest.raises(ProviderTimeoutError):
                await adapter.chat_completion("k", req)
