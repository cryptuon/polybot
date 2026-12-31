"""Optional process-local OTLP tracing. Import the SDK only when configured."""

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from functools import cache
from typing import Any

from polybot.config import get_settings


@cache
def _tracer() -> Any:
    settings = get_settings()
    endpoint = settings.otel_exporter_otlp_endpoint.strip()
    if not endpoint:
        return None

    try:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        exporter = OTLPSpanExporter(endpoint=endpoint.rstrip("/") + "/v1/traces")
        resource = Resource.create({"service.name": settings.otel_service_name})
        provider = TracerProvider(resource=resource)
        provider.add_span_processor(BatchSpanProcessor(exporter))
        return provider.get_tracer("polybot")
    except Exception:
        logging.getLogger(__name__).warning(
            "Tracing unavailable. Check the otel extra and OTLP configuration."
        )
        return None


@contextmanager
def span(name: str, **attributes: Any) -> Iterator[dict[str, Any]]:
    """Collect span attributes without exporting exception messages or stack traces."""
    tracer = _tracer()
    if tracer is None:
        yield attributes
        return

    from opentelemetry.trace import SpanKind, StatusCode

    kind = SpanKind.CLIENT if "gen_ai.operation.name" in attributes else SpanKind.INTERNAL
    with tracer.start_as_current_span(
        name, kind=kind, record_exception=False, set_status_on_exception=False
    ) as current:
        try:
            yield attributes
        except Exception:
            current.set_status(StatusCode.ERROR)
            raise
        finally:
            current.set_attributes(attributes)
            if attributes.get("outcome") == "error" or attributes.get("success") is False:
                current.set_status(StatusCode.ERROR)
