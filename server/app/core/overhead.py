"""LR6: direct accounting of CPU time spent on logging and tracing inside the API process.

Counters are exported in Prometheus format at /metrics (multiprocess mode, so every uvicorn
worker is included). They are compared with container-level CPU/RAM from cAdvisor (A/B runs).

What is measured directly (thread CPU time, time.thread_time, i.e. excluding waits/IO sleep):
  logging : every Handler.handle() call — filtering, formatting and writing a record;
  tracing : span creation (Tracer.start_span), span end processing (SpanProcessor.on_end)
            and export (serialisation + OTLP/HTTP send in the BatchSpanProcessor thread).
Not separable this way (only visible in the A/B comparison): attribute setting inside
instrumentation wrappers, context propagation, the CPU of the Docker log driver for stdout.
"""

from __future__ import annotations

import logging
import time

from prometheus_client import Counter

LOG_CPU = Counter("studymate_logging_cpu_seconds", "Thread CPU time spent in log handlers", ["handler"])
LOG_WALL = Counter("studymate_logging_wall_seconds", "Wall time spent in log handlers (incl. IO waits)", ["handler"])
LOG_RECORDS = Counter("studymate_log_records", "Log records written", ["handler", "level"])
LOG_BYTES = Counter("studymate_log_bytes", "Bytes of formatted log records", ["handler"])

TRACE_CPU = Counter("studymate_tracing_cpu_seconds", "Thread CPU time spent on tracing", ["stage"])
TRACE_SPANS = Counter("studymate_tracing_spans", "Spans created/ended/exported", ["event"])
TRACE_EXPORT_FAILURES = Counter("studymate_tracing_export_failures", "Failed span export batches")


def measure_handler(handler: logging.Handler, name: str) -> logging.Handler:
    """Wraps handle() and format() of a handler with CPU/bytes accounting."""
    cpu, wall = LOG_CPU.labels(name), LOG_WALL.labels(name)
    size = LOG_BYTES.labels(name)
    records: dict[str, Counter] = {}
    original_handle, original_format = handler.handle, handler.format

    def handle(record: logging.LogRecord):
        t_cpu, t_wall = time.thread_time(), time.perf_counter()
        try:
            return original_handle(record)
        finally:
            cpu.inc(time.thread_time() - t_cpu)
            wall.inc(time.perf_counter() - t_wall)
            counter = records.get(record.levelname)
            if counter is None:
                counter = records[record.levelname] = LOG_RECORDS.labels(name, record.levelname)
            counter.inc()

    last_counted: list[int] = [0]

    def format_(record: logging.LogRecord) -> str:
        text = original_format(record)
        # RotatingFileHandler formats each record twice (shouldRollover + emit): the CPU of
        # both calls is real and stays in LOG_CPU, but the bytes are counted once.
        if id(record) != last_counted[0]:
            last_counted[0] = id(record)
            size.inc(len(text) + 1)
        return text

    handler.handle = handle  # type: ignore[method-assign]
    handler.format = format_  # type: ignore[method-assign]
    return handler
