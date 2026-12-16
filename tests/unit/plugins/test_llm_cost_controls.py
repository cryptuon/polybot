"""Unit tests for LLMPlugin cost controls (token budget, hourly cap, model allow-list)."""

import json
import logging
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from polybot.plugins.base import MarketContext
from polybot.plugins.llm_plugin import LLMPlugin


def _make_context() -> MarketContext:
    return MarketContext(
        market_id="mkt-1",
        question="Will BTC close above $100k this week?",
        current_yes_price=0.55,
        current_no_price=0.45,
        spread=0.02,
    )


def _mock_anthropic_response(input_tokens: int, output_tokens: int) -> MagicMock:
    payload = {
        "content": [
            {
                "text": json.dumps(
                    {
                        "yes_probability": 0.72,
                        "confidence": 0.85,
                        "reasoning": "Strong momentum",
                    }
                )
            }
        ],
        "usage": {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
        },
    }
    resp = MagicMock()
    resp.raise_for_status = MagicMock()
    resp.json = MagicMock(return_value=payload)
    return resp


def _mock_openai_response(total_tokens: int) -> MagicMock:
    payload = {
        "choices": [
            {
                "message": {
                    "content": json.dumps(
                        {
                            "yes_probability": 0.65,
                            "confidence": 0.8,
                            "reasoning": "Macro tailwinds",
                        }
                    )
                }
            }
        ],
        "usage": {
            "total_tokens": total_tokens,
        },
    }
    resp = MagicMock()
    resp.raise_for_status = MagicMock()
    resp.json = MagicMock(return_value=payload)
    return resp


class TestAllowedModels:
    """Tests for model allow-list enforcement during initialization."""

    @pytest.mark.asyncio
    async def test_initialize_succeeds_when_model_in_allow_list(self) -> None:
        plugin = LLMPlugin()
        await plugin.initialize(
            {
                "provider": "anthropic",
                "api_key": "test-key",
                "model": "claude-sonnet-4-20250514",
                "allowed_models": ["claude-sonnet-4-20250514", "gpt-4o"],
            }
        )
        assert plugin.get_info()["model"] == "claude-sonnet-4-20250514"
        assert plugin.get_info()["allowed_models"] == ["claude-sonnet-4-20250514", "gpt-4o"]
        await plugin.shutdown()

    @pytest.mark.asyncio
    async def test_initialize_fails_when_model_not_in_allow_list(self) -> None:
        plugin = LLMPlugin()
        with pytest.raises(ValueError, match="not in allowed_models"):
            await plugin.initialize(
                {
                    "provider": "openai",
                    "api_key": "test-key",
                    "model": "gpt-4-turbo",
                    "allowed_models": ["gpt-4o", "claude-sonnet-4-20250514"],
                }
            )
        # Client should not be created when validation fails
        assert plugin._client is None

    @pytest.mark.asyncio
    async def test_initialize_fails_with_empty_allow_list(self) -> None:
        plugin = LLMPlugin()
        with pytest.raises(ValueError, match="not in allowed_models"):
            await plugin.initialize(
                {
                    "provider": "anthropic",
                    "api_key": "test-key",
                    "model": "claude-sonnet-4-20250514",
                    "allowed_models": [],
                }
            )

    @pytest.mark.asyncio
    async def test_initialize_rejects_non_positive_budgets(self) -> None:
        plugin = LLMPlugin()
        with pytest.raises(ValueError, match="max_tokens_per_day"):
            await plugin.initialize(
                {
                    "api_key": "test-key",
                    "max_tokens_per_day": 0,
                }
            )
        with pytest.raises(ValueError, match="max_requests_per_hour"):
            await plugin.initialize(
                {
                    "api_key": "test-key",
                    "max_requests_per_hour": -5,
                }
            )

    @pytest.mark.asyncio
    async def test_initialize_falls_back_to_ai_model_settings(self) -> None:
        fake_settings = SimpleNamespace(
            perplexity_api_key="",
            ai_model=SimpleNamespace(
                max_tokens_per_day=5000,
                max_requests_per_hour=10,
                allowed_models=["gpt-4o"],
            ),
        )
        plugin = LLMPlugin()
        with (
            patch("polybot.plugins.llm_plugin.get_settings", return_value=fake_settings),
            pytest.raises(ValueError, match="not in allowed_models"),
        ):
            await plugin.initialize(
                {
                    "provider": "anthropic",
                    "api_key": "test-key",
                    "model": "claude-sonnet-4-20250514",
                }
            )

    @pytest.mark.asyncio
    async def test_caller_cannot_widen_operator_model_list(self) -> None:
        settings = SimpleNamespace(
            perplexity_api_key="", ai_model=SimpleNamespace(allowed_models=["gpt-4o"])
        )
        with (
            patch("polybot.plugins.llm_plugin.get_settings", return_value=settings),
            pytest.raises(ValueError, match="not in allowed_models"),
        ):
            await LLMPlugin().initialize(
                {
                    "provider": "openai",
                    "api_key": "test-key",
                    "model": "other-model",
                    "allowed_models": ["gpt-4o", "other-model"],
                }
            )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("requested", [None, 5000, 50])
    async def test_operator_budgets_are_ceilings(self, requested: int | None) -> None:
        settings = SimpleNamespace(
            perplexity_api_key="",
            ai_model=SimpleNamespace(max_tokens_per_day=500, max_requests_per_hour=100),
        )
        plugin = LLMPlugin()
        with patch("polybot.plugins.llm_plugin.get_settings", return_value=settings):
            await plugin.initialize(
                {
                    "api_key": "test-key",
                    "max_tokens_per_day": requested,
                    "max_requests_per_hour": requested,
                }
            )
        try:
            info = plugin.get_info()
            assert info["max_tokens_per_day"] == (min(requested, 500) if requested else 500)
            assert info["max_requests_per_hour"] == (min(requested, 100) if requested else 100)
        finally:
            await plugin.shutdown()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("requested", ["500", True, 2.5])
    async def test_caller_budget_must_be_positive_integer(self, requested: object) -> None:
        with pytest.raises(ValueError, match="max_tokens_per_day must be a positive integer"):
            await LLMPlugin().initialize({"api_key": "test-key", "max_tokens_per_day": requested})


class TestDailyTokenBudget:
    """Tests for daily UTC token budget enforcement, warning deduplication, and midnight reset."""

    @pytest.mark.asyncio
    async def test_anthropic_budget_exhaustion_returns_no_trade_and_warns_once(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        plugin = LLMPlugin()
        await plugin.initialize(
            {
                "provider": "anthropic",
                "api_key": "test-key",
                "model": "claude-sonnet-4-20250514",
                "max_tokens_per_day": 1000,
            }
        )

        mock_post = AsyncMock(return_value=_mock_anthropic_response(600, 450))
        plugin._client = MagicMock(post=mock_post, aclose=AsyncMock())

        with (
            patch("polybot.plugins.llm_plugin.record_llm_tokens") as mock_tokens_metric,
            patch("polybot.plugins.llm_plugin.record_llm_budget_exhausted") as mock_exhausted,
            caplog.at_level(logging.WARNING, logger="polybot.plugins.llm_plugin"),
        ):
            # First call succeeds and consumes 1050 tokens (>= 1000 budget)
            pred1 = await plugin.predict(_make_context())
            assert pred1.yes_probability == pytest.approx(0.72)
            assert pred1.confidence == pytest.approx(0.85)
            assert mock_post.await_count == 1
            mock_tokens_metric.assert_called_once_with(
                provider="anthropic", model="claude-sonnet-4-20250514", tokens=1050
            )
            assert mock_exhausted.call_count == 0

            # Second call hits budget -> no-trade prediction, no HTTP call, 1 warning
            pred2 = await plugin.predict(_make_context())
            assert pred2.yes_probability == 0.5
            assert pred2.confidence == 0.0
            assert pred2.reasoning is not None
            assert "budget exhausted" in pred2.reasoning.lower()
            assert mock_post.await_count == 1
            assert mock_exhausted.call_count == 1

            # Third call also returns no-trade, increments metric, does NOT log another warning
            pred3 = await plugin.predict(_make_context())
            assert pred3.confidence == 0.0
            assert mock_post.await_count == 1
            assert mock_exhausted.call_count == 2

        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 1
        assert "budget exhausted" in warnings[0].message.lower()
        await plugin.shutdown()

    @pytest.mark.asyncio
    async def test_openai_budget_exhaustion_tracks_total_tokens(self) -> None:
        plugin = LLMPlugin()
        await plugin.initialize(
            {
                "provider": "openai",
                "api_key": "test-key",
                "model": "gpt-4o",
                "max_tokens_per_day": 500,
            }
        )

        mock_post = AsyncMock(return_value=_mock_openai_response(500))
        plugin._client = MagicMock(post=mock_post, aclose=AsyncMock())

        with (
            patch("polybot.plugins.llm_plugin.record_llm_tokens") as mock_tokens_metric,
            patch("polybot.plugins.llm_plugin.record_llm_budget_exhausted") as mock_exhausted,
        ):
            pred1 = await plugin.predict(_make_context())
            assert pred1.confidence == pytest.approx(0.8)
            mock_tokens_metric.assert_called_once_with(
                provider="openai", model="gpt-4o", tokens=500
            )

            pred2 = await plugin.predict(_make_context())
            assert pred2.yes_probability == 0.5
            assert pred2.confidence == 0.0
            assert mock_post.await_count == 1
            assert mock_exhausted.call_count == 1
        await plugin.shutdown()

    @pytest.mark.asyncio
    async def test_daily_budget_resets_at_utc_midnight(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        day1_late = datetime(2026, 12, 16, 23, 59, 50, tzinfo=UTC)
        day2_early = datetime(2026, 12, 17, 0, 0, 5, tzinfo=UTC)
        current_time = [day1_late]

        plugin = LLMPlugin()
        plugin._utc_now = lambda: current_time[0]  # type: ignore[method-assign]
        await plugin.initialize(
            {
                "provider": "openai",
                "api_key": "test-key",
                "model": "gpt-4o",
                "max_tokens_per_day": 500,
            }
        )

        mock_post = AsyncMock(return_value=_mock_openai_response(500))
        plugin._client = MagicMock(post=mock_post, aclose=AsyncMock())

        with caplog.at_level(logging.WARNING, logger="polybot.plugins.llm_plugin"):
            # Consume full budget on day 1
            await plugin.predict(_make_context())
            exhausted_pred = await plugin.predict(_make_context())
            assert exhausted_pred.confidence == 0.0
            assert mock_post.await_count == 1

            # Cross UTC midnight -> budget and warning flag reset
            current_time[0] = day2_early
            day2_pred = await plugin.predict(_make_context())
            assert day2_pred.confidence == pytest.approx(0.8)
            assert mock_post.await_count == 2
            assert plugin.get_info()["daily_tokens_used"] == 500
            assert plugin.get_info()["total_tokens_used"] == 1000

            # Exhausting again on day 2 logs one fresh warning
            day2_exhausted = await plugin.predict(_make_context())
            assert day2_exhausted.confidence == 0.0
            assert mock_post.await_count == 2

        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 2
        await plugin.shutdown()


class TestHourlyRequestLimit:
    """Tests for optional sliding-window max_requests_per_hour."""

    @pytest.mark.asyncio
    async def test_hourly_request_limit_enforced_and_recovers(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        t0 = datetime(2026, 12, 16, 12, 0, 0, tzinfo=UTC)
        current_time = [t0]

        plugin = LLMPlugin()
        plugin._utc_now = lambda: current_time[0]  # type: ignore[method-assign]
        await plugin.initialize(
            {
                "provider": "openai",
                "api_key": "test-key",
                "model": "gpt-4o",
                "max_requests_per_hour": 2,
            }
        )

        mock_post = AsyncMock(return_value=_mock_openai_response(100))
        plugin._client = MagicMock(post=mock_post, aclose=AsyncMock())

        with (
            patch("polybot.plugins.llm_plugin.record_llm_budget_exhausted") as mock_exhausted,
            caplog.at_level(logging.WARNING, logger="polybot.plugins.llm_plugin"),
        ):
            # First two requests succeed
            assert (await plugin.predict(_make_context())).confidence == pytest.approx(0.8)
            assert (await plugin.predict(_make_context())).confidence == pytest.approx(0.8)
            assert mock_post.await_count == 2

            # Third and fourth within the same hour return no-trade and log once
            pred3 = await plugin.predict(_make_context())
            pred4 = await plugin.predict(_make_context())
            assert pred3.confidence == 0.0
            assert pred4.confidence == 0.0
            assert pred3.reasoning is not None
            assert "hourly" in pred3.reasoning.lower()
            assert mock_post.await_count == 2
            assert mock_exhausted.call_count == 2

            # Advance past 1 hour -> window clears and requests succeed again
            current_time[0] = t0 + timedelta(hours=1, seconds=1)
            pred5 = await plugin.predict(_make_context())
            assert pred5.confidence == pytest.approx(0.8)
            assert mock_post.await_count == 3

        warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert len(warnings) == 1
        await plugin.shutdown()
