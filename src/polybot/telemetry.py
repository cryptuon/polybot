"""Optional OpenTelemetry tracing for PolyBot.

Tracing is off by default and ``opentelemetry-*`` packages are optional extras
(``pip install polybot-trader[otel]``). When OpenTelemetry is not installed or
not configured, every helper in this module is a zero-cost no-op.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

logger = logging.getLogger(__name__)

try:
    from opentelemetry import trace as otel_trace
    from opentelemetry.trace import StatusCode

    OTEL_AVAILABLE = True
except ImportError:
    otel_trace = None  # type: ignore[assignment]
    StatusCode = None  # type: ignore[assignment,misc]
    OTEL_AVAILABLE = False

_TRACER_NAME = "polybot"


class _NoOpSpan:
    """Lightweight stand-in when OpenTelemetry is unavailable."""

    def set_attribute(self, key: str, value: Any) -> None:
        return None

    def set_attributes(self, attributes: dict[str, Any]) -> None:
        return None

    def record_exception(self, exception: BaseException) -> None:
        return None

    def set_status(self, status: Any, description: str | None = None) -> None:
        return None


def set_span_error(span: Any, description: str) -> None:
    """Mark a span as errored if OpenTelemetry is available."""
    if OTEL_AVAILABLE and StatusCode is not None and hasattr(span, "set_status"):
        span.set_status(StatusCode.ERROR, description)


def configure_tracing(
    *,
    service_name: str | None = None,
    endpoint: str | None = None,
    exporter: Any | None = None,
) -> bool:
    """Configure OpenTelemetry tracing if enabled via arguments or environment.

    Reads ``OTEL_EXPORTER_OTLP_ENDPOINT`` and ``OTEL_SERVICE_NAME`` (default
    ``"polybot"``) when not explicitly passed. Returns ``True`` if a
    ``TracerProvider`` was configured, or ``False`` if tracing remains disabled.
    """
    resolved_endpoint = (
        endpoint if endpoint is not None else os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT")
    )
    if not resolved_endpoint and exporter is None:
        return False

    if not OTEL_AVAILABLE:
        logger.warning(
            "OTEL_EXPORTER_OTLP_ENDPOINT is set, but OpenTelemetry is not installed. "
            "Install with: pip install 'polybot-trader[otel]'"
        )
        return False

    try:
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor
    except ImportError:
        logger.warning(
            "opentelemetry-sdk is not installed. Install with: pip install 'polybot-trader[otel]'"
        )
        return False

    resolved_service = service_name or os.getenv("OTEL_SERVICE_NAME") or _TRACER_NAME
    resource = Resource.create({"service.name": resolved_service})
    provider = TracerProvider(resource=resource)

    if exporter is not None:
        provider.add_span_processor(SimpleSpanProcessor(exporter))
    else:
        try:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
                OTLPSpanExporter,
            )
        except ImportError:
            logger.warning(
                "opentelemetry-exporter-otlp-proto-http is not installed. "
                "Install with: pip install 'polybot-trader[otel]'"
            )
            return False

        otlp_exporter = OTLPSpanExporter(endpoint=resolved_endpoint)
        provider.add_span_processor(BatchSpanProcessor(otlp_exporter))

    otel_trace.set_tracer_provider(provider)
    logger.info(
        "OpenTelemetry tracing configured (service=%s, endpoint=%s)",
        resolved_service,
        resolved_endpoint or "custom-exporter",
    )
    return True


@contextmanager
def start_span(
    name: str,
    attributes: dict[str, Any] | None = None,
) -> Iterator[Any]:
    """Start an OpenTelemetry span, or yield a no-op span when unavailable."""
    if not OTEL_AVAILABLE or otel_trace is None:
        yield _NoOpSpan()
        return

    tracer = otel_trace.get_tracer(_TRACER_NAME)
    with tracer.start_as_current_span(name) as span:
        if attributes:
            for key, value in attributes.items():
                if value is not None:
                    span.set_attribute(key, value)
        try:
            yield span
        except Exception as exc:
            span.record_exception(exc)
            set_span_error(span, str(exc))
            raise
