"""Optional OpenTelemetry span exporter for trace events.

When TOMATO_OTEL_ENABLED=true, every trace event is also emitted as an OTel
span so teams can pipe data into Datadog, Grafana Tempo, Jaeger, etc.
"""
from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger(__name__)

SERVICE_NAME = "tomato-ai-service"
# Trace event field -> value when the event does not have it.
SPAN_FIELDS = {
    "request_id": "", "trace_id": "", "tenant_id": 0, "provider": "", "model": "",
    "status": 200, "latency_ms": 0, "prompt_tokens": 0, "completion_tokens": 0,
}

_tracer = None


def init(endpoint: str) -> None:
    global _tracer
    # Imported here so the packages are only loaded when the export is on.
    try:
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        provider = TracerProvider(resource=Resource.create({"service.name": SERVICE_NAME}))
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint, insecure=True)))
        _tracer = provider.get_tracer("tomato.ai")
        log.info("otel exporter initialised, endpoint=%s", endpoint)
    except Exception:
        log.exception("failed to initialise otel exporter")


def emit_span(event: dict[str, Any]) -> None:
    if _tracer is None:
        return
    try:
        from opentelemetry.trace import StatusCode

        attributes = {f"llm.{name}": event.get(name, default) for name, default in SPAN_FIELDS.items()}
        with _tracer.start_as_current_span("llm.completion", attributes=attributes) as span:
            if attributes["llm.status"] >= 400:
                span.set_status(StatusCode.ERROR)
    except Exception:
        log.debug("otel span emit failed (non-critical)")
