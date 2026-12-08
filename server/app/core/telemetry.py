"""LR6: OpenTelemetry tracing (FastAPI + SQLAlchemy -> OTLP/HTTP -> Jaeger).

TRACING_ENABLED=false: nothing from OpenTelemetry is even imported — the "off" variant has zero
tracing code on the request path, so the A/B comparison measures the full cost of tracing.
"""
from __future__ import annotations

import logging
import time
from contextlib import contextmanager

from app.core.config import settings
from app.core.overhead import TRACE_CPU, TRACE_EXPORT_FAILURES, TRACE_SPANS

logger = logging.getLogger(__name__)
_STATE = {"enabled": False}


def tracing_active() -> bool:
    return _STATE["enabled"]


def current_trace_ids() -> tuple[str, str]:
    """trace_id/span_id for log correlation ('-' when tracing is off or no active span)."""
    if not _STATE["enabled"]:
        return "-", "-"
    from opentelemetry import trace

    ctx = trace.get_current_span().get_span_context()
    if not ctx.is_valid:
        return "-", "-"
    return f"{ctx.trace_id:032x}", f"{ctx.span_id:016x}"


def setup_tracing(app) -> None:
    if not settings.tracing_enabled:
        logger.info("Tracing disabled (TRACING_ENABLED=false)")
        return

    from opentelemetry import trace
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult
    from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased

    from app.db.session import engine

    stage_create, stage_end, stage_export = (TRACE_CPU.labels(s) for s in ("create", "end", "export"))
    spans_created, spans_ended, spans_exported = (TRACE_SPANS.labels(e) for e in ("created", "ended", "exported"))

    class MeasuredTracer(trace.Tracer):
        def __init__(self, inner):
            self._inner = inner

        def start_span(self, name, context=None, kind=trace.SpanKind.INTERNAL, attributes=None, links=None,
                       start_time=None, record_exception=True, set_status_on_exception=True):
            started = time.thread_time()
            span = self._inner.start_span(name, context, kind, attributes, links, start_time,
                                          record_exception, set_status_on_exception)
            stage_create.inc(time.thread_time() - started)
            spans_created.inc()
            return span

        @contextmanager
        def start_as_current_span(self, name, context=None, kind=trace.SpanKind.INTERNAL, attributes=None,
                                  links=None, start_time=None, record_exception=True,
                                  set_status_on_exception=True, end_on_exit=True):
            span = self.start_span(name, context, kind, attributes, links, start_time,
                                   record_exception, set_status_on_exception)
            with trace.use_span(span, end_on_exit=end_on_exit, record_exception=record_exception,
                                set_status_on_exception=set_status_on_exception) as current:
                yield current

    class MeasuredTracerProvider(TracerProvider):
        def get_tracer(self, *args, **kwargs):
            return MeasuredTracer(super().get_tracer(*args, **kwargs))

    class MeasuredSpanProcessor(SpanProcessor):
        def __init__(self, inner: SpanProcessor):
            self._inner = inner

        def on_start(self, span, parent_context=None):
            self._inner.on_start(span, parent_context=parent_context)

        def on_end(self, span):
            started = time.thread_time()
            self._inner.on_end(span)
            stage_end.inc(time.thread_time() - started)
            spans_ended.inc()

        def shutdown(self):
            self._inner.shutdown()

        def force_flush(self, timeout_millis: int = 30000) -> bool:
            return self._inner.force_flush(timeout_millis)

    class MeasuredExporter(SpanExporter):
        def __init__(self, inner: SpanExporter):
            self._inner = inner

        def export(self, spans):
            started = time.thread_time()
            result = self._inner.export(spans)
            stage_export.inc(time.thread_time() - started)
            if result == SpanExportResult.SUCCESS:
                spans_exported.inc(len(spans))
            else:
                TRACE_EXPORT_FAILURES.inc()
            return result

        def shutdown(self):
            self._inner.shutdown()

        def force_flush(self, timeout_millis: int = 30000) -> bool:
            return self._inner.force_flush(timeout_millis)

    resource = Resource.create({
        "service.name": settings.otel_service_name,
        "service.version": app.version,
        "deployment.environment": settings.otel_environment,
    })
    provider = MeasuredTracerProvider(resource=resource, sampler=ParentBased(TraceIdRatioBased(settings.otel_sample_ratio)))
    exporter = MeasuredExporter(OTLPSpanExporter(endpoint=f"{settings.otel_exporter_otlp_endpoint.rstrip('/')}/v1/traces"))
    provider.add_span_processor(
        MeasuredSpanProcessor(BatchSpanProcessor(exporter, max_queue_size=settings.otel_bsp_max_queue_size))
    )
    trace.set_tracer_provider(provider)

    FastAPIInstrumentor.instrument_app(app, tracer_provider=provider, excluded_urls="health,metrics")
    SQLAlchemyInstrumentor().instrument(engine=engine, tracer_provider=provider, enable_commenter=False)
    _STATE["enabled"] = True
    logger.info(
        "Tracing enabled | endpoint=%s | sample_ratio=%s", settings.otel_exporter_otlp_endpoint, settings.otel_sample_ratio
    )
