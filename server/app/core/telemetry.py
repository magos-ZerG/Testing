"""LR6: OpenTelemetry tracing (FastAPI + SQLAlchemy -> OTLP/HTTP -> Jaeger).

TRACING_ENABLED=false: nothing from OpenTelemetry is even imported — the "off" variant has zero
tracing code on the request path, so the A/B comparison measures the full cost of tracing.
"""

from __future__ import annotations

import logging

from app.core.config import settings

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
    from app.core import telemetry_otel  # OpenTelemetry is imported only here

    telemetry_otel.install(app)
    _STATE["enabled"] = True
    logger.info(
        "Tracing enabled | endpoint=%s | sample_ratio=%s",
        settings.otel_exporter_otlp_endpoint,
        settings.otel_sample_ratio,
    )
