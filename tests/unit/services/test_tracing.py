"""Offline tracing tests for executor, MCP and model calls."""

from collections.abc import Iterator
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from opentelemetry.exporter.otlp.proto.http import trace_exporter
from opentelemetry.sdk.trace import export
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from polybot import tracing
from polybot.mcp import server
from polybot.models.messages import Signal, SignalAction
from polybot.plugins.llm_plugin import LLMPlugin
from polybot.services.executor import ExecutorService


@pytest.fixture
def spans(monkeypatch: pytest.MonkeyPatch) -> Iterator[InMemorySpanExporter]:
    exporter = InMemorySpanExporter()
    endpoint = "http://127.0.0.1:4318"
    settings = Mock(otel_exporter_otlp_endpoint=endpoint, otel_service_name="demo")
    monkeypatch.setattr(tracing, "get_settings", lambda: settings)
    factory = Mock(return_value=exporter)
    monkeypatch.setattr(trace_exporter, "OTLPSpanExporter", factory)
    monkeypatch.setattr(export, "BatchSpanProcessor", SimpleSpanProcessor)
    tracing._tracer.cache_clear()
    try:
        yield exporter
        factory.assert_called_once_with(endpoint=endpoint + "/v1/traces")
        assert exporter.get_finished_spans()[0].resource.attributes["service.name"] == "demo"
    finally:
        tracing._tracer.cache_clear()


def test_tracing_off_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    from polybot.config import Settings

    settings = Settings(_env_file=None)
    monkeypatch.setattr(tracing, "get_settings", lambda: settings)
    tracing._tracer.cache_clear()
    try:
        assert tracing._tracer() is None
    finally:
        tracing._tracer.cache_clear()


@pytest.mark.parametrize("shadow,approved", [(True, None), (False, False), (False, True)])
async def test_signal_trace(
    spans: InMemorySpanExporter, shadow: bool, approved: bool | None
) -> None:
    service = ExecutorService()
    service._is_shadow_mode = AsyncMock(return_value=shadow)
    service._shadow_tracker = Mock()
    service._shadow_tracker.get_stats.return_value = {}
    service._validate_risk = Mock(return_value=approved)
    service._submit_order = AsyncMock(return_value={"success": True})
    signal = Signal(
        strategy="demo",
        market_id="market",
        token_id="token",
        action=SignalAction.BUY,
        price=0.5,
        size=1,
    )
    await service._execute_signal(signal)
    *children, root = spans.get_finished_spans()
    assert root.name == "executor.execute_signal"
    assert root.attributes["strategy"] == "demo"
    assert root.attributes["market_id"] == "market"
    assert root.attributes["shadow"] is shadow
    assert all(child.parent == root.context for child in children)
    expected = ["executor.simulate_signal"] if shadow else ["executor.validate_risk"]
    if approved:
        expected.append("executor.place_order")
    assert [child.name for child in children] == expected
    if approved:
        assert children[1].attributes["success"] is True
    if not shadow:
        assert children[0].attributes["risk.approved"] is approved
        assert root.attributes["risk.approved"] is approved


@pytest.mark.parametrize("allowed", [True, False])
async def test_tool_trace(
    spans: InMemorySpanExporter, monkeypatch: pytest.MonkeyPatch, allowed: bool
) -> None:
    monkeypatch.setattr(server, "audit_log", AsyncMock())
    monkeypatch.setattr(server, "handle_tool_call", AsyncMock(return_value="ok"))
    limiter = Mock()
    limiter.allow.return_value = allowed
    await server.run_tool_call("demo", {"private": "secret"}, limiter)
    (span,) = spans.get_finished_spans()
    assert span.attributes["tool.name"] == "demo"
    assert span.attributes["outcome"] == ("success" if allowed else "error")
    assert "secret" not in span.to_json()


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
async def test_model_trace(spans: InMemorySpanExporter, provider: str) -> None:
    plugin = LLMPlugin()
    plugin._provider = provider
    plugin._model = "demo"
    if provider == "openai":
        call = plugin._call_openai
        data = {
            "choices": [{"message": {"content": "{}"}}],
            "usage": {"prompt_tokens": 7, "completion_tokens": 3},
        }
    else:
        call = plugin._call_anthropic
        data = {"content": [{"text": "{}"}], "usage": {"input_tokens": 7, "output_tokens": 3}}
    plugin._client = AsyncMock()
    plugin._client.post.return_value = httpx.Response(
        200, json=data, request=httpx.Request("POST", "https://example.org")
    )
    await call("secret prompt")
    plugin._client.post.side_effect = ValueError("secret prompt")
    with pytest.raises(ValueError):
        await call("secret prompt")
    span, failed = spans.get_finished_spans()
    assert span.attributes["gen_ai.operation.name"] == "chat"
    assert span.attributes["gen_ai.request.model"] == "demo"
    assert span.attributes["gen_ai.usage.input_tokens"] == 7
    assert span.attributes["gen_ai.usage.output_tokens"] == 3
    assert failed.status.is_ok is False
    assert "secret" not in span.to_json() + failed.to_json()
