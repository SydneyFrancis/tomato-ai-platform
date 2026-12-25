"""Optional OpenTelemetry span exporter for trace events.

When TOMATO_OTEL_ENABLED=true, every trace event is also emitted as an OTel
span so teams can pipe data into Datadog, Grafana Tempo, Jaeger, etc.
"""
from __future__ import annotations

import logging
from typing import Any

log = logging.getLogger(__name__)

_tracer = None
_enabled = False


def init(endpoint: str, service_name: str = "tomato-ai-service") -> None:
    global _tracer, _enabled
    try:
        from opentelemetry import trace as otel_trace
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        resource = Resource.create({"service.name": service_name})
        provider = TracerProvider(resource=resource)
        exporter = OTLPSpanExporter(endpoint=endpoint, insecure=True)
        provider.add_span_processor(BatchSpanProcessor(exporter))
        otel_trace.set_tracer_provider(provider)
        _tracer = otel_trace.get_tracer("tomato.ai")
        _enabled = True
        log.info("otel exporter initialised, endpoint=%s", endpoint)
    except ImportError:
        log.info("opentelemetry packages not installed, otel export disabled")
    except Exception:
        log.exception("failed to initialise otel exporter")


def emit_span(event: dict[str, Any]) -> None:
    if not _enabled or _tracer is None:
        return
    try:
        from opentelemetry import trace as otel_trace

        with _tracer.start_as_current_span(
            "llm.completion",
            attributes={
                "llm.request_id": event.get("request_id", ""),
                "llm.trace_id": event.get("trace_id", ""),
                "llm.tenant_id": event.get("tenant_id", 0),
                "llm.provider": event.get("provider", ""),
                "llm.model": event.get("model", ""),
                "llm.status": event.get("status", 200),
                "llm.latency_ms": event.get("latency_ms", 0),
                "llm.prompt_tokens": event.get("prompt_tokens", 0),
                "llm.completion_tokens": event.get("completion_tokens", 0),
            },
        ) as span:
            if event.get("status", 200) >= 400:
                span.set_status(otel_trace.StatusCode.ERROR)
    except Exception:
        log.debug("otel span emit failed (non-critical)")
