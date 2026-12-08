"""LR6: one trace per BDD scenario and export of the traces as CI artifacts.

Each scenario gets a W3C `traceparent` header (random trace id, sampled). Every API request of the
scenario carries it, so all server spans (HTTP + SQL) of the scenario form one trace in Jaeger.
The parent span named in the header is the scenario itself: after the scenario the test sends it to
Jaeger over OTLP/HTTP (service `studymate-bdd-tests`), so every trace has a root
"Сценарий: …" with the scenario's duration and status, and Jaeger shows the trace as complete.
After the run the traces are fetched from Jaeger (API v3, OTLP JSON) into /reports/traces/:
  NN-<scenario>.json  — the trace (can be opened in any OTLP-compatible viewer / Jaeger UI upload);
  index.md / index.json — scenario -> status -> trace id -> spans, duration, operations, errors.
"""

from __future__ import annotations

import json
import re
import secrets
import time
from pathlib import Path

import requests


def new_traceparent() -> tuple[str, str]:
    trace_id = secrets.token_hex(16)
    return trace_id, f"00-{trace_id}-{secrets.token_hex(8)}-01"


def _attr(key: str, value) -> dict:
    if isinstance(value, bool):
        return {"key": key, "value": {"boolValue": value}}
    if isinstance(value, list):
        return {"key": key, "value": {"arrayValue": {"values": [{"stringValue": str(v)} for v in value]}}}
    return {"key": key, "value": {"stringValue": str(value)}}


def send_scenario_span(
    otlp_url: str, traceparent: str, scenario, start_ns: int, end_ns: int, environment: str = "lab5-bdd"
) -> None:
    """Root span of the scenario trace: its span id is the parent id every server span refers to."""
    _, trace_id, span_id, _ = traceparent.split("-")
    status = scenario.status.name
    failed = status in ("failed", "error")
    span = {
        "traceId": trace_id,
        "spanId": span_id,
        "name": f"Сценарий: {scenario.name}",
        "kind": 1,
        "startTimeUnixNano": str(start_ns),
        "endTimeUnixNano": str(max(end_ns, start_ns)),
        "attributes": [
            _attr("bdd.feature", scenario.feature.name),
            _attr("bdd.scenario", scenario.name),
            _attr("bdd.status", status),
            _attr("bdd.tags", sorted(scenario.effective_tags)),
            _attr("bdd.location", str(scenario.location)),
        ],
        "status": {"code": 2, "message": f"scenario {status}"} if failed else {"code": 1},
    }
    payload = {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [
                        _attr("service.name", "studymate-bdd-tests"),
                        _attr("deployment.environment", environment),
                    ]
                },
                "scopeSpans": [{"scope": {"name": "lab5.behave"}, "spans": [span]}],
            }
        ]
    }
    response = requests.post(f"{otlp_url.rstrip('/')}/v1/traces", json=payload, timeout=10)
    response.raise_for_status()


def _spans(payload: dict) -> list[dict]:
    result = payload.get("result", payload)
    return [
        span
        for rs in result.get("resourceSpans", [])
        for ss in rs.get("scopeSpans", [])
        for span in ss.get("spans", [])
    ]


def fetch_trace(jaeger_url: str, trace_id: str, settle_s: float = 20.0) -> dict | None:
    """Waits until the span count stops growing (BatchSpanProcessor exports every ~5 s)."""
    deadline, last_count, payload = time.monotonic() + settle_s, -1, None
    while time.monotonic() < deadline:
        response = requests.get(f"{jaeger_url}/api/v3/traces/{trace_id}", timeout=10)
        if response.status_code == 200:
            payload = response.json()
            count = len(_spans(payload))
            if count and count == last_count:
                return payload
            last_count = count
        time.sleep(2)
    return payload


def _kind_is(span: dict, number: int, name: str) -> bool:
    # OTLP JSON encodes enums either as numbers or as names, depending on the producer.
    return span.get("kind") in (number, name)


def _is_error(span: dict) -> bool:
    return (span.get("status") or {}).get("code") in (2, "STATUS_CODE_ERROR")


def _names(spans: list[dict], predicate) -> list[str]:
    return [s["name"] for s in spans if predicate(s)]


def _duration_ms(spans: list[dict]) -> float:
    start = min(int(s["startTimeUnixNano"]) for s in spans)
    end = max(int(s["endTimeUnixNano"]) for s in spans)
    return round((end - start) / 1e6, 1)


def summarize(payload: dict | None) -> dict:
    spans = _spans(payload or {})
    if not spans:
        return {"spans": 0}
    servers = _names(spans, lambda s: _kind_is(s, 2, "SPAN_KIND_SERVER"))
    return {
        "spans": len(spans),
        "http_requests": len(servers),
        "sql_spans": len(_names(spans, lambda s: _kind_is(s, 3, "SPAN_KIND_CLIENT"))),
        "duration_ms": _duration_ms(spans),
        "operations": sorted(set(servers)),
        "error_spans": _names(spans, _is_error),
    }


def export_all(jaeger_url: str, records: list[dict], out_dir: Path, ui_url: str) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    time.sleep(6)  # let the last BatchSpanProcessor batch leave the API
    index = []
    for number, rec in enumerate(records, 1):
        payload = fetch_trace(jaeger_url, rec["trace_id"])
        slug = re.sub(r"[^\w]+", "-", rec["scenario"], flags=re.UNICODE).strip("-").lower()[:60]
        file = out_dir / f"{number:02d}-{slug}.json"
        if payload:
            file.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
        index.append(
            {
                **rec,
                **summarize(payload),
                "file": file.name if payload else None,
                "jaeger_ui": f"{ui_url}/trace/{rec['trace_id']}",
            }
        )
    (out_dir / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        "# Трассы BDD-сценариев (OpenTelemetry → Jaeger)",
        "",
        "Один сценарий = одна трасса (общий `traceparent` на все запросы сценария); "
        "корневой спан — сам сценарий (сервис `studymate-bdd-tests`).",
        "",
        "| # | Фича | Сценарий | Статус | Trace ID | Спанов | HTTP | SQL | Длит., мс | Спанов с ошибкой | Файл |",
        "|---|---|---|---|---|---:|---:|---:|---:|---:|---|",
    ]
    for n, r in enumerate(index, 1):
        lines.append(
            f"| {n} | {r['feature']} | {r['scenario']} | {r['status']} | `{r['trace_id']}` | {r['spans']} | "
            f"{r.get('http_requests', 0)} | {r.get('sql_spans', 0)} | {r.get('duration_ms', '—')} | "
            f"{len(r.get('error_spans', []))} | {r['file'] or '—'} |"
        )
    lines += ["", "Открыть трассу: Jaeger UI → Search → Trace ID, или *Upload JSON* с файлом из этой папки."]
    (out_dir / "index.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Traces exported: {sum(1 for r in index if r['file'])}/{len(index)} -> {out_dir}")
