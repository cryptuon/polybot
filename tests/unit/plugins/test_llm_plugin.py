"""Unit tests for LLMPlugin configurable endpoints, headers, and providers."""

import json

import httpx
import pytest

from polybot.plugins.base import MarketContext
from polybot.plugins.llm_plugin import LLMPlugin

SAMPLE_PREDICTION_JSON = json.dumps(
    {
        "yes_probability": 0.65,
        "confidence": 0.8,
        "reasoning": "Market looks slightly underpriced.",
    }
)


def _sample_context() -> MarketContext:
    return MarketContext(
        market_id="mkt-1",
        question="Will BTC close above $100k this week?",
        current_yes_price=0.55,
        current_no_price=0.45,
        spread=0.02,
    )


def _make_mock_client(
    captured: list[httpx.Request],
    response_body: dict[str, object],
) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json=response_body)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _openai_response() -> dict[str, object]:
    return {
        "choices": [{"message": {"content": SAMPLE_PREDICTION_JSON}}],
        "usage": {"total_tokens": 120},
    }


def _anthropic_response() -> dict[str, object]:
    return {
        "content": [{"text": SAMPLE_PREDICTION_JSON}],
        "usage": {"input_tokens": 80, "output_tokens": 40},
    }


@pytest.mark.asyncio
async def test_anthropic_default_url_and_headers():
    captured: list[httpx.Request] = []
    plugin = LLMPlugin()
    await plugin.initialize({"provider": "anthropic", "api_key": "ant-key"})
    plugin._client = _make_mock_client(captured, _anthropic_response())

    pred = await plugin.predict(_sample_context())

    assert pred.yes_probability == pytest.approx(0.65)
    assert pred.confidence == pytest.approx(0.8)
    assert len(captured) == 1
    req = captured[0]
    assert str(req.url) == "https://api.anthropic.com/v1/messages"
    assert req.headers["x-api-key"] == "ant-key"
    assert req.headers["anthropic-version"] == "2023-06-01"
    await plugin.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "base_url,expected_url",
    [
        ("https://gateway.corp/anthropic", "https://gateway.corp/anthropic/v1/messages"),
        ("https://gateway.corp/anthropic/", "https://gateway.corp/anthropic/v1/messages"),
        ("https://gateway.corp/anthropic/v1", "https://gateway.corp/anthropic/v1/messages"),
        (
            "https://gateway.corp/anthropic/v1/messages",
            "https://gateway.corp/anthropic/v1/messages",
        ),
    ],
)
async def test_anthropic_custom_base_url_and_extra_headers(base_url: str, expected_url: str):
    captured: list[httpx.Request] = []
    plugin = LLMPlugin()
    await plugin.initialize(
        {
            "provider": "anthropic",
            "api_key": "ant-key",
            "base_url": base_url,
            "extra_headers": {"X-Tenant-ID": "desk-1"},
        }
    )
    plugin._client = _make_mock_client(captured, _anthropic_response())

    pred = await plugin.predict(_sample_context())

    assert pred.yes_probability == pytest.approx(0.65)
    req = captured[0]
    assert str(req.url) == expected_url
    assert req.headers["x-api-key"] == "ant-key"
    assert req.headers["x-tenant-id"] == "desk-1"
    await plugin.shutdown()


@pytest.mark.asyncio
async def test_openai_default_url_and_headers():
    captured: list[httpx.Request] = []
    plugin = LLMPlugin()
    await plugin.initialize({"provider": "openai", "api_key": "sk-test"})
    plugin._client = _make_mock_client(captured, _openai_response())

    pred = await plugin.predict(_sample_context())

    assert pred.yes_probability == pytest.approx(0.65)
    req = captured[0]
    assert str(req.url) == "https://api.openai.com/v1/chat/completions"
    assert req.headers["authorization"] == "Bearer sk-test"
    body = json.loads(req.content)
    assert body["model"] == "gpt-4o"
    await plugin.shutdown()


@pytest.mark.asyncio
async def test_openai_custom_base_url_and_extra_headers():
    captured: list[httpx.Request] = []
    plugin = LLMPlugin()
    await plugin.initialize(
        {
            "provider": "openai",
            "api_key": "proxy-key",
            "base_url": "https://litellm.internal/v1/",
            "model": "gpt-4o-mini",
            "extra_headers": {"X-Gateway-User": "polybot"},
        }
    )
    plugin._client = _make_mock_client(captured, _openai_response())

    pred = await plugin.predict(_sample_context())

    assert pred.yes_probability == pytest.approx(0.65)
    req = captured[0]
    assert str(req.url) == "https://litellm.internal/v1/chat/completions"
    assert req.headers["authorization"] == "Bearer proxy-key"
    assert req.headers["x-gateway-user"] == "polybot"
    await plugin.shutdown()


@pytest.mark.asyncio
async def test_openai_compatible_ollama_without_api_key():
    captured: list[httpx.Request] = []
    plugin = LLMPlugin()
    await plugin.initialize(
        {
            "provider": "openai_compatible",
            "base_url": "http://localhost:11434/v1",
            "model": "llama3.1",
        }
    )
    plugin._client = _make_mock_client(captured, _openai_response())

    pred = await plugin.predict(_sample_context())

    assert pred.yes_probability == pytest.approx(0.65)
    req = captured[0]
    assert str(req.url) == "http://localhost:11434/v1/chat/completions"
    assert "authorization" not in req.headers
    body = json.loads(req.content)
    assert body["model"] == "llama3.1"
    assert "response_format" not in body
    await plugin.shutdown()


@pytest.mark.asyncio
async def test_openai_compatible_vllm_with_api_key_and_extra_headers():
    captured: list[httpx.Request] = []
    plugin = LLMPlugin()
    await plugin.initialize(
        {
            "provider": "openai_compatible",
            "base_url": "https://vllm.internal/v1",
            "model": "Qwen/Qwen2.5-72B-Instruct",
            "api_key": "vllm-secret",
            "extra_headers": {"X-Org": "quant"},
        }
    )
    plugin._client = _make_mock_client(captured, _openai_response())

    pred = await plugin.predict(_sample_context())

    assert pred.yes_probability == pytest.approx(0.65)
    req = captured[0]
    assert str(req.url) == "https://vllm.internal/v1/chat/completions"
    assert req.headers["authorization"] == "Bearer vllm-secret"
    assert req.headers["x-org"] == "quant"
    await plugin.shutdown()


@pytest.mark.asyncio
async def test_azure_openai_root_base_url():
    captured: list[httpx.Request] = []
    plugin = LLMPlugin()
    await plugin.initialize(
        {
            "provider": "azure_openai",
            "base_url": "https://my-resource.openai.azure.com",
            "model": "gpt-4o",
            "api_version": "2024-06-01",
            "api_key": "az-secret",
            "extra_headers": {"X-Correlation-ID": "abc-123"},
        }
    )
    plugin._client = _make_mock_client(captured, _openai_response())

    pred = await plugin.predict(_sample_context())

    assert pred.yes_probability == pytest.approx(0.65)
    req = captured[0]
    assert (
        str(req.url)
        == "https://my-resource.openai.azure.com/openai/deployments/gpt-4o/chat/completions?api-version=2024-06-01"
    )
    assert req.headers["api-key"] == "az-secret"
    assert "authorization" not in req.headers
    assert req.headers["x-correlation-id"] == "abc-123"
    body = json.loads(req.content)
    assert "model" not in body
    await plugin.shutdown()


@pytest.mark.asyncio
async def test_azure_openai_via_openai_provider_and_deployment_url():
    captured: list[httpx.Request] = []
    plugin = LLMPlugin()
    await plugin.initialize(
        {
            "provider": "openai",
            "base_url": "https://my-resource.openai.azure.com/openai/deployments/gpt-4o",
            "api_version": "2024-06-01",
            "api_key": "az-secret",
        }
    )
    plugin._client = _make_mock_client(captured, _openai_response())

    pred = await plugin.predict(_sample_context())

    assert pred.yes_probability == pytest.approx(0.65)
    req = captured[0]
    assert (
        str(req.url)
        == "https://my-resource.openai.azure.com/openai/deployments/gpt-4o/chat/completions?api-version=2024-06-01"
    )
    assert req.headers["api-key"] == "az-secret"
    assert "authorization" not in req.headers
    await plugin.shutdown()


@pytest.mark.asyncio
async def test_validation_errors():
    plugin = LLMPlugin()

    with pytest.raises(ValueError, match="base_url is required"):
        await plugin.initialize({"provider": "openai_compatible", "model": "llama3.1"})

    with pytest.raises(ValueError, match="base_url is required"):
        await plugin.initialize({"provider": "azure_openai", "api_key": "az-key"})

    with pytest.raises(ValueError, match="API key is required"):
        await plugin.initialize({"provider": "openai"})

    with pytest.raises(ValueError, match="extra_headers must be a dict"):
        await plugin.initialize(
            {
                "provider": "openai",
                "api_key": "sk-test",
                "extra_headers": ["invalid"],
            }
        )


@pytest.mark.asyncio
async def test_client_trusts_env_for_proxy_and_ssl_cert():
    plugin = LLMPlugin()
    await plugin.initialize(
        {
            "provider": "openai_compatible",
            "base_url": "http://localhost:11434/v1",
            "model": "llama3.1",
        }
    )
    assert plugin._client is not None
    assert plugin._client._trust_env is True
    assert plugin.get_info()["base_url"] == "http://localhost:11434/v1"
    await plugin.shutdown()
