"""Unit tests for LLMPlugin configurable endpoints, headers, and providers."""

import json
import logging
import math
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from polybot.api import metrics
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


class _Clock:
    """Controllable UTC clock for budget tests."""

    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now


async def _budget_plugin(
    captured: list[httpx.Request], clock: _Clock, **limits: object
) -> LLMPlugin:
    plugin = LLMPlugin()
    await plugin.initialize({"provider": "openai", "api_key": "sk-test", **limits})
    plugin._client = _make_mock_client(captured, _openai_response())  # 120 tokens per call
    plugin._now = clock  # type: ignore[method-assign]
    return plugin


@pytest.mark.asyncio
async def test_daily_token_budget_returns_no_trade_prediction(caplog):
    captured: list[httpx.Request] = []
    clock = _Clock(datetime(2026, 12, 20, 12, 0, tzinfo=UTC))
    plugin = await _budget_plugin(captured, clock, max_tokens_per_day=200)

    # 120 tokens, then 240: the second call starts below the budget
    assert (await plugin.predict(_sample_context())).confidence == pytest.approx(0.8)
    assert (await plugin.predict(_sample_context())).confidence == pytest.approx(0.8)
    assert len(captured) == 2

    with caplog.at_level(logging.WARNING, logger="polybot.plugins.llm_plugin"):
        first = await plugin.predict(_sample_context())
        second = await plugin.predict(_sample_context())

    for pred in (first, second):
        assert pred.confidence == 0.0
        assert pred.yes_probability == pytest.approx(0.55)  # market price: no edge
        assert "max_tokens_per_day" in (pred.reasoning or "")
    assert len(captured) == 2  # no further provider calls
    warnings = [r for r in caplog.records if "budget exhausted" in r.getMessage()]
    assert len(warnings) == 1
    assert plugin.get_info()["tokens_used_today"] == 240
    await plugin.shutdown()


@pytest.mark.asyncio
async def test_daily_token_budget_resets_at_utc_midnight():
    captured: list[httpx.Request] = []
    clock = _Clock(datetime(2026, 12, 20, 23, 59, tzinfo=UTC))
    plugin = await _budget_plugin(captured, clock, max_tokens_per_day=100)

    await plugin.predict(_sample_context())  # 120 tokens: budget used up
    assert (await plugin.predict(_sample_context())).confidence == 0.0
    assert len(captured) == 1

    clock.now = datetime(2026, 12, 21, 0, 0, tzinfo=UTC)
    pred = await plugin.predict(_sample_context())
    assert pred.confidence == pytest.approx(0.8)
    assert len(captured) == 2
    assert plugin.get_info()["tokens_used_today"] == 120
    await plugin.shutdown()


@pytest.mark.asyncio
async def test_hourly_request_limit_uses_a_rolling_hour():
    captured: list[httpx.Request] = []
    start = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
    clock = _Clock(start)
    plugin = await _budget_plugin(captured, clock, max_requests_per_hour=2)

    await plugin.predict(_sample_context())
    clock.now = start + timedelta(minutes=10)
    await plugin.predict(_sample_context())
    clock.now = start + timedelta(minutes=30)
    limited = await plugin.predict(_sample_context())
    assert limited.confidence == 0.0
    assert "max_requests_per_hour" in (limited.reasoning or "")
    assert len(captured) == 2

    # The first call leaves the window one hour after it was made
    clock.now = start + timedelta(hours=1, seconds=1)
    assert (await plugin.predict(_sample_context())).confidence == pytest.approx(0.8)
    assert len(captured) == 3
    await plugin.shutdown()


@pytest.mark.asyncio
async def test_budget_metrics_are_recorded(monkeypatch):
    tokens: list[tuple[str, str, int]] = []
    exhausted: list[str] = []
    monkeypatch.setattr(
        metrics, "record_llm_tokens", lambda provider, model, n: tokens.append((provider, model, n))
    )
    monkeypatch.setattr(metrics, "record_llm_budget_exhausted", exhausted.append)

    captured: list[httpx.Request] = []
    clock = _Clock(datetime(2026, 12, 20, 12, 0, tzinfo=UTC))
    plugin = await _budget_plugin(captured, clock, max_tokens_per_day=100)
    await plugin.predict(_sample_context())
    await plugin.predict(_sample_context())

    assert tokens == [("openai", "gpt-4o", 120)]
    assert exhausted == ["max_tokens_per_day"]
    await plugin.shutdown()


@pytest.mark.asyncio
async def test_allowed_models():
    plugin = LLMPlugin()
    await plugin.initialize(
        {"provider": "openai", "api_key": "sk-test", "allowed_models": ["gpt-4o", "gpt-4o-mini"]}
    )
    await plugin.shutdown()

    with pytest.raises(ValueError, match="not in allowed_models"):
        await LLMPlugin().initialize(
            {
                "provider": "openai",
                "api_key": "sk-test",
                "model": "gpt-4.1",
                "allowed_models": ["gpt-4o"],
            }
        )

    # The provider default model is checked too
    with pytest.raises(ValueError, match="not in allowed_models"):
        await LLMPlugin().initialize(
            {"provider": "anthropic", "api_key": "ant-key", "allowed_models": ["gpt-4o"]}
        )

    with pytest.raises(ValueError, match="allowed_models must be a list"):
        await LLMPlugin().initialize(
            {"provider": "openai", "api_key": "sk-test", "allowed_models": "gpt-4o"}
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["max_tokens_per_day", "max_requests_per_hour"])
@pytest.mark.parametrize("value", [0, -1, 1.5, "100", True])
async def test_budget_limits_must_be_positive_integers(key, value):
    with pytest.raises(ValueError, match=f"{key} must be a positive integer"):
        await LLMPlugin().initialize({"provider": "openai", "api_key": "sk-test", key: value})


def _fallback_tokens(plugin: LLMPlugin, max_tokens: int = 1024) -> int:
    """The estimate the plugin counts when a response reports no usable usage."""
    prompt = plugin._build_prompt(_sample_context())
    return max_tokens + math.ceil(len(prompt.encode("utf-8")) / 3)


@pytest.mark.asyncio
async def test_openai_response_without_usage_counts_an_estimate(caplog):
    captured: list[httpx.Request] = []
    clock = _Clock(datetime(2026, 12, 20, 12, 0, tzinfo=UTC))
    plugin = await _budget_plugin(captured, clock, max_tokens_per_day=10_000)
    plugin._client = _make_mock_client(
        captured, {"choices": [{"message": {"content": SAMPLE_PREDICTION_JSON}}]}
    )
    expected = _fallback_tokens(plugin)

    with caplog.at_level(logging.WARNING, logger="polybot.plugins.llm_plugin"):
        assert (await plugin.predict(_sample_context())).confidence == pytest.approx(0.8)
        assert (await plugin.predict(_sample_context())).confidence == pytest.approx(0.8)

    assert plugin.get_info()["tokens_used_today"] == 2 * expected
    warnings = [r for r in caplog.records if "no usable token usage" in r.getMessage()]
    assert len(warnings) == 1
    await plugin.shutdown()


@pytest.mark.asyncio
async def test_response_without_usage_still_trips_the_daily_budget():
    captured: list[httpx.Request] = []
    clock = _Clock(datetime(2026, 12, 20, 12, 0, tzinfo=UTC))
    plugin = await _budget_plugin(captured, clock, max_tokens_per_day=1500)
    plugin._client = _make_mock_client(
        captured, {"choices": [{"message": {"content": SAMPLE_PREDICTION_JSON}}]}
    )

    estimate = _fallback_tokens(plugin)
    assert estimate < 1500 < 2 * estimate
    await plugin.predict(_sample_context())  # one estimate: still below the budget
    await plugin.predict(_sample_context())  # two estimates: budget used up
    limited = await plugin.predict(_sample_context())
    assert limited.confidence == 0.0
    assert "max_tokens_per_day" in (limited.reasoning or "")
    assert len(captured) == 2
    await plugin.shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "usage",
    [
        {"input_tokens": "80", "output_tokens": 40},
        {"input_tokens": 80},
        {"input_tokens": -5, "output_tokens": 40},
        None,
    ],
)
async def test_anthropic_invalid_usage_counts_an_estimate(usage):
    plugin = LLMPlugin()
    await plugin.initialize({"provider": "anthropic", "api_key": "ant-key", "max_tokens": 300})
    body: dict[str, object] = {"content": [{"text": SAMPLE_PREDICTION_JSON}]}
    if usage is not None:
        body["usage"] = usage
    plugin._client = _make_mock_client([], body)

    assert (await plugin.predict(_sample_context())).confidence == pytest.approx(0.8)
    assert plugin.get_info()["tokens_used_today"] == _fallback_tokens(plugin, 300)
    await plugin.shutdown()


@pytest.mark.asyncio
async def test_openai_usage_without_total_uses_prompt_and_completion_tokens():
    plugin = LLMPlugin()
    await plugin.initialize({"provider": "openai", "api_key": "sk-test"})
    plugin._client = _make_mock_client(
        [],
        {
            "choices": [{"message": {"content": SAMPLE_PREDICTION_JSON}}],
            "usage": {"prompt_tokens": 90, "completion_tokens": 25},
        },
    )
    await plugin.predict(_sample_context())
    assert plugin.get_info()["tokens_used_today"] == 115
    await plugin.shutdown()


@pytest.mark.asyncio
async def test_non_json_success_response_is_counted():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>gateway</html>")

    plugin = LLMPlugin()
    await plugin.initialize({"provider": "openai", "api_key": "sk-test", "max_tokens": 200})
    plugin._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    pred = await plugin.predict(_sample_context())
    assert pred.confidence == 0.0  # error prediction, no trade
    assert plugin.get_info()["tokens_used_today"] == _fallback_tokens(plugin, 200)
    await plugin.shutdown()


async def _grounded_plugin(perplexity_body: dict[str, object], monkeypatch) -> LLMPlugin:
    plugin = LLMPlugin()
    await plugin.initialize(
        {
            "provider": "openai",
            "api_key": "sk-test",
            "use_perplexity_grounding": True,
            "perplexity_api_key": "pplx-test",
            "max_tokens_per_day": 100_000,
        }
    )
    plugin._client = _make_mock_client([], _openai_response())  # 120 tokens
    plugin._perplexity_client = _make_mock_client([], perplexity_body)
    return plugin


@pytest.mark.asyncio
async def test_perplexity_grounding_tokens_count_towards_the_budget(monkeypatch):
    tokens: list[tuple[str, str, int]] = []
    monkeypatch.setattr(
        metrics, "record_llm_tokens", lambda provider, model, n: tokens.append((provider, model, n))
    )
    plugin = await _grounded_plugin(
        {"choices": [{"message": {"content": "No news."}}], "usage": {"total_tokens": 300}},
        monkeypatch,
    )

    await plugin.predict(_sample_context())
    assert plugin.get_info()["tokens_used_today"] == 420
    assert tokens == [("perplexity", "sonar", 300), ("openai", "gpt-4o", 120)]
    await plugin.shutdown()


@pytest.mark.asyncio
async def test_perplexity_grounding_without_usage_counts_an_estimate(monkeypatch):
    plugin = await _grounded_plugin(
        {"choices": [{"message": {"content": "No news."}}]},
        monkeypatch,
    )
    await plugin.predict(_sample_context())

    question = _sample_context().question
    prompt_text = (
        "You are a news researcher. Provide a brief, factual summary of recent news relevant "
        "to the question. Focus on the last 7 days. Be concise.\n"
        f"What are the latest news and developments related to: {question}"
    )
    estimate = 512 + math.ceil(len(prompt_text.encode("utf-8")) / 3)
    assert plugin.get_info()["tokens_used_today"] == estimate + 120
    await plugin.shutdown()
