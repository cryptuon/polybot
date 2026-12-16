"""Unit tests for optional OpenTelemetry tracing across executor, MCP, and LLM plugin."""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from opentelemetry import trace as otel_trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from polybot import telemetry
from polybot.models.messages import Signal, SignalAction
from polybot.plugins.base import MarketContext
from polybot.plugins.llm_plugin import LLMPlugin
from polybot.services.executor import ExecutorService


@pytest.fixture
def span_exporter():
    """Install a fresh in-memory TracerProvider for each test."""
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    with patch.object(otel_trace, "get_tracer", side_effect=provider.get_tracer):
        yield exporter
    exporter.clear()


def _build_minimal_executor() -> ExecutorService:
    executor = ExecutorService.__new__(ExecutorService)
    executor._logger = MagicMock()
    executor._logs_client = None
    executor._ws_manager = None
    executor._pending_orders = {}
    executor._order_lock = MagicMock()
    executor._order_lock.__aenter__ = AsyncMock(return_value=None)
    executor._order_lock.__aexit__ = AsyncMock(return_value=None)
    executor._publish_event = AsyncMock()
    shadow_trade = SimpleNamespace(id="shadow-001", simulated_fill_price=0.45)
    executor._shadow_tracker = MagicMock()
    executor._shadow_tracker.simulate_signal.return_value = shadow_trade
    executor._shadow_tracker.get_stats.return_value = {
        "total_realized_pnl": 0.0,
        "total_unrealized_pnl": 0.0,
        "total_trades": 1,
    }
    return executor


def _make_signal() -> Signal:
    return Signal(
        strategy="arbitrage",
        market_id="mkt-otel-1",
        token_id="tok-yes-1",
        action=SignalAction.BUY,
        price=0.45,
        size=25.0,
        reason="YES+NO < 1.0",
        confidence=0.92,
    )


class TestTelemetryConfigurationAndFallback:
    """Tracing is off by default and degrades to a no-op when OTel is unavailable."""

    def test_configure_tracing_disabled_by_default(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
        assert telemetry.configure_tracing() is False

    def test_noop_span_when_otel_unavailable(self) -> None:
        with patch.object(telemetry, "OTEL_AVAILABLE", False):
            with telemetry.start_span("test.op", attributes={"k": "v"}) as span:
                span.set_attribute("a", 1)
                telemetry.set_span_error(span, "ignored")

            with pytest.raises(RuntimeError, match="boom"), telemetry.start_span("test.err"):
                raise RuntimeError("boom")


class TestExecutorSpans:
    """Signal-to-order spans in ExecutorService."""

    @pytest.mark.asyncio
    async def test_shadow_trade_emits_execute_signal_span(
        self, span_exporter: InMemorySpanExporter
    ) -> None:
        executor = _build_minimal_executor()
        executor._is_shadow_mode = AsyncMock(return_value=True)

        result = await executor._execute_signal(_make_signal())
        assert result["success"] is True

        spans = span_exporter.get_finished_spans()
        assert len(spans) == 1
        span = spans[0]
        assert span.name == "polybot.executor.execute_signal"
        assert span.attributes["polybot.strategy"] == "arbitrage"
        assert span.attributes["polybot.market_id"] == "mkt-otel-1"
        assert span.attributes["polybot.shadow"] is True
        assert span.attributes["polybot.order.result"] == "simulated"
        assert span.attributes["polybot.order.id"] == "shadow-001"

    @pytest.mark.asyncio
    async def test_live_trade_emits_nested_signal_risk_and_order_spans(
        self, span_exporter: InMemorySpanExporter
    ) -> None:
        executor = _build_minimal_executor()
        executor._is_shadow_mode = AsyncMock(return_value=False)
        executor._risk_manager = MagicMock()
        executor._risk_manager.check_pre_trade.return_value = SimpleNamespace(
            approved=True,
            reason=None,
            warnings=[],
            adjusted_size=None,
        )
        executor._client = MagicMock(
            has_private_key=False,
            place_order=AsyncMock(return_value={"orderID": "ord-otel-7", "orderHash": "0x1"}),
        )
        executor._state_client = MagicMock(save_order=AsyncMock())

        result = await executor._execute_signal(_make_signal())
        assert result == {"success": True, "order_id": "ord-otel-7"}

        spans = {s.name: s for s in span_exporter.get_finished_spans()}
        assert set(spans.keys()) == {
            "polybot.executor.execute_signal",
            "polybot.executor.validate_risk",
            "polybot.executor.place_order",
        }

        exec_span = spans["polybot.executor.execute_signal"]
        risk_span = spans["polybot.executor.validate_risk"]
        order_span = spans["polybot.executor.place_order"]

        # Risk and order spans are children of execute_signal
        assert risk_span.parent is not None
        assert risk_span.parent.span_id == exec_span.context.span_id
        assert order_span.parent is not None
        assert order_span.parent.span_id == exec_span.context.span_id

        assert exec_span.attributes["polybot.shadow"] is False
        assert exec_span.attributes["polybot.risk.approved"] is True
        assert exec_span.attributes["polybot.order.result"] == "placed"
        assert risk_span.attributes["polybot.risk.approved"] is True
        assert order_span.attributes["polybot.order.id"] == "ord-otel-7"
        assert order_span.attributes["polybot.order.outcome"] == "placed"

    @pytest.mark.asyncio
    async def test_risk_rejected_emits_reason_attribute(
        self, span_exporter: InMemorySpanExporter
    ) -> None:
        executor = _build_minimal_executor()
        executor._is_shadow_mode = AsyncMock(return_value=False)
        executor._risk_manager = MagicMock()
        executor._risk_manager.check_pre_trade.return_value = SimpleNamespace(
            approved=False,
            reason="Max exposure exceeded",
            warnings=[],
            adjusted_size=None,
        )

        result = await executor._execute_signal(_make_signal())
        assert result["success"] is False

        spans = {s.name: s for s in span_exporter.get_finished_spans()}
        assert spans["polybot.executor.validate_risk"].attributes["polybot.risk.approved"] is False
        assert (
            spans["polybot.executor.validate_risk"].attributes["polybot.risk.reason"]
            == "Max exposure exceeded"
        )
        assert (
            spans["polybot.executor.execute_signal"].attributes["polybot.order.result"]
            == "risk_rejected"
        )


class TestMCPServerSpans:
    """Spans emitted by MCP server call_tool."""

    @pytest.mark.asyncio
    async def test_mcp_call_tool_emits_span_for_ok_and_permission_denied(
        self, span_exporter: InMemorySpanExporter
    ) -> None:
        from polybot.mcp.server import create_mcp_server

        fake_settings = SimpleNamespace(
            mcp=SimpleNamespace(
                audit_log_enabled=False,
                ai_trading_mode="shadow",
                allow_cli_execution=False,
            )
        )

        registered: dict[str, object] = {}

        class _StubServer:
            def __init__(self, name: str) -> None:
                self.name = name

            def list_tools(self):
                def decorator(fn):
                    registered["list_tools"] = fn
                    return fn

                return decorator

            def call_tool(self):
                def decorator(fn):
                    registered["call_tool"] = fn
                    return fn

                return decorator

        with (
            patch("polybot.mcp.server.Server", _StubServer),
            patch("polybot.mcp.server.get_settings", return_value=fake_settings),
            patch(
                "polybot.mcp.server.handle_tool_call",
                new=AsyncMock(side_effect=['{"markets": []}', PermissionError("live mode off")]),
            ),
        ):
            create_mcp_server()
            call_tool_fn = registered["call_tool"]
            assert callable(call_tool_fn)

            ok_res = await call_tool_fn("list_markets", {})
            denied_res = await call_tool_fn("submit_order", {})

        assert ok_res[0].text == '{"markets": []}'
        assert "Permission denied" in denied_res[0].text

        spans = span_exporter.get_finished_spans()
        assert len(spans) == 2
        assert spans[0].name == "polybot.mcp.call_tool"
        assert spans[0].attributes["mcp.tool.name"] == "list_markets"
        assert spans[0].attributes["mcp.tool.outcome"] == "ok"

        assert spans[1].name == "polybot.mcp.call_tool"
        assert spans[1].attributes["mcp.tool.name"] == "submit_order"
        assert spans[1].attributes["mcp.tool.outcome"] == "permission_denied"


class TestLLMPluginGenAISpans:
    """GenAI semantic convention spans for Anthropic and OpenAI without prompt capture."""

    @pytest.mark.asyncio
    async def test_anthropic_and_openai_emit_genai_spans_without_prompts(
        self, span_exporter: InMemorySpanExporter
    ) -> None:
        context = MarketContext(
            market_id="mkt-llm-1",
            question="SENSITIVE_PROMPT_TEXT_DO_NOT_RECORD",
            current_yes_price=0.5,
            current_no_price=0.5,
            spread=0.01,
        )

        # 1. Anthropic call
        anth_plugin = LLMPlugin()
        await anth_plugin.initialize(
            {
                "provider": "anthropic",
                "api_key": "test-key",
                "model": "claude-sonnet-4-20250514",
            }
        )
        anth_resp = MagicMock()
        anth_resp.raise_for_status = MagicMock()
        anth_resp.json.return_value = {
            "content": [
                {"text": json.dumps({"yes_probability": 0.7, "confidence": 0.8, "reasoning": "ok"})}
            ],
            "usage": {"input_tokens": 320, "output_tokens": 80},
        }
        anth_plugin._client = MagicMock(post=AsyncMock(return_value=anth_resp), aclose=AsyncMock())
        await anth_plugin.predict(context)
        await anth_plugin.shutdown()

        # 2. OpenAI call
        oai_plugin = LLMPlugin()
        await oai_plugin.initialize(
            {
                "provider": "openai",
                "api_key": "test-key",
                "model": "gpt-4o",
            }
        )
        oai_resp = MagicMock()
        oai_resp.raise_for_status = MagicMock()
        oai_resp.json.return_value = {
            "choices": [
                {
                    "message": {
                        "content": json.dumps(
                            {"yes_probability": 0.6, "confidence": 0.75, "reasoning": "ok"}
                        )
                    }
                }
            ],
            "usage": {"prompt_tokens": 210, "completion_tokens": 45, "total_tokens": 255},
        }
        oai_plugin._client = MagicMock(post=AsyncMock(return_value=oai_resp), aclose=AsyncMock())
        await oai_plugin.predict(context)
        await oai_plugin.shutdown()

        spans = span_exporter.get_finished_spans()
        assert len(spans) == 2

        anth_span, oai_span = spans
        assert anth_span.attributes["gen_ai.operation.name"] == "chat"
        assert anth_span.attributes["gen_ai.system"] == "anthropic"
        assert anth_span.attributes["gen_ai.request.model"] == "claude-sonnet-4-20250514"
        assert anth_span.attributes["gen_ai.usage.input_tokens"] == 320
        assert anth_span.attributes["gen_ai.usage.output_tokens"] == 80

        assert oai_span.attributes["gen_ai.operation.name"] == "chat"
        assert oai_span.attributes["gen_ai.system"] == "openai"
        assert oai_span.attributes["gen_ai.request.model"] == "gpt-4o"
        assert oai_span.attributes["gen_ai.usage.input_tokens"] == 210
        assert oai_span.attributes["gen_ai.usage.output_tokens"] == 45

        # Prompts must NOT be recorded on spans by default
        for span in spans:
            serialized = json.dumps(dict(span.attributes))
            assert "SENSITIVE_PROMPT_TEXT_DO_NOT_RECORD" not in serialized
            assert "gen_ai.prompt" not in span.attributes
