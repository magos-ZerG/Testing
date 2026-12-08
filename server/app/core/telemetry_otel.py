"""LR6/LR7: OpenTelemetry pipeline with CPU accounting (imported only when TRACING_ENABLED=true).

Kept separate from app.core.telemetry so that the "tracing off" variant never imports OpenTelemetry.
"""

from __future__ import annotations

import time
from contextlib import contextmanager

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExporter, SpanExportResult
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased

from app.core.config import settings
from app.core.overhead import TRACE_CPU, TRACE_EXPORT_FAILURES, TRACE_SPANS

_STAGE_CREATE, _STAGE_END, _STAGE_EXPORT = (TRACE_CPU.labels(s) for s in ("create", "end", "export"))
_SPANS_CREATED, _SPANS_ENDED, _SPANS_EXPORTED = (TRACE_SPANS.labels(e) for e in ("created", "ended", "exported"))


class MeasuredTracer(trace.Tracer):
    """Counts thread CPU time of span creation (Tracer.start_span)."""

    def __init__(self, inner: trace.Tracer):
        self._inner = inner

    def start_span(
        self,
        name,
        context=None,
        kind=trace.SpanKind.INTERNAL,
        attributes=None,
        links=None,
        start_time=None,
        record_exception=True,
        set_status_on_exception=True,
    ):
        started = time.thread_time()
        span = self._inner.start_span(
            name, context, kind, attributes, links, start_time, record_exception, set_status_on_exception
        )
        _STAGE_CREATE.inc(time.thread_time() - started)
        _SPANS_CREATED.inc()
        return span

    # The SDK declares an internal "agnostic" context manager type; a plain contextlib one behaves the same.
    @contextmanager
    def start_as_current_span(  # type: ignore[override]
        self,
        name,
        context=None,
        kind=trace.SpanKind.INTERNAL,
        attributes=None,
        links=None,
        start_time=None,
        record_exception=True,
        set_status_on_exception=True,
        end_on_exit=True,
    ):
        span = self.start_span(
            name, context, kind, attributes, links, start_time, record_exception, set_status_on_exception
        )
        with trace.use_span(
            span,
            end_on_exit=end_on_exit,
            record_exception=record_exception,
            set_status_on_exception=set_status_on_exception,
        ) as current:
            yield current


class MeasuredTracerProvider(TracerProvider):
    def get_tracer(self, *args, **kwargs):
        return MeasuredTracer(super().get_tracer(*args, **kwargs))


class MeasuredSpanProcessor(SpanProcessor):
    """Counts thread CPU time of span end processing (SpanProcessor.on_end)."""

    def __init__(self, inner: SpanProcessor):
        self._inner = inner

    def on_start(self, span, parent_context=None):
        self._inner.on_start(span, parent_context=parent_context)

    def on_end(self, span):
        started = time.thread_time()
        self._inner.on_end(span)
        _STAGE_END.inc(time.thread_time() - started)
        _SPANS_ENDED.inc()

    def shutdown(self):
        self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._inner.force_flush(timeout_millis)


class MeasuredExporter(SpanExporter):
    """Counts thread CPU time of serialisation + OTLP/HTTP send (BatchSpanProcessor thread)."""

    def __init__(self, inner: SpanExporter):
        self._inner = inner

    def export(self, spans):
        started = time.thread_time()
        result = self._inner.export(spans)
        _STAGE_EXPORT.inc(time.thread_time() - started)
        if result == SpanExportResult.SUCCESS:
            _SPANS_EXPORTED.inc(len(spans))
        else:
            TRACE_EXPORT_FAILURES.inc()
        return result

    def shutdown(self):
        self._inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self._inner.force_flush(timeout_millis)


def install(app) -> None:
    """Instruments FastAPI + SQLAlchemy and exports spans via OTLP/HTTP."""
    from app.db.session import engine

    resource = Resource.create(
        {
            "service.name": settings.otel_service_name,
            "service.version": app.version,
            "deployment.environment": settings.otel_environment,
        }
    )
    provider = MeasuredTracerProvider(
        resource=resource, sampler=ParentBased(TraceIdRatioBased(settings.otel_sample_ratio))
    )
    exporter = MeasuredExporter(
        OTLPSpanExporter(endpoint=f"{settings.otel_exporter_otlp_endpoint.rstrip('/')}/v1/traces")
    )
    provider.add_span_processor(
        MeasuredSpanProcessor(BatchSpanProcessor(exporter, max_queue_size=settings.otel_bsp_max_queue_size))
    )
    trace.set_tracer_provider(provider)
    FastAPIInstrumentor.instrument_app(app, tracer_provider=provider, excluded_urls="health,metrics")
    SQLAlchemyInstrumentor().instrument(engine=engine, tracer_provider=provider, enable_commenter=False)
