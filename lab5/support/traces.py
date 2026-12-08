"""LR6: one trace per BDD scenario and export of the traces as CI artifacts.

Each scenario gets a W3C `traceparent` header (random trace id, sampled). Every API request of the
scenario carries it, so all server spans (HTTP + SQL) of the scenario form one trace in Jaeger.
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


def _spans(payload: dict) -> list[dict]:
    result = payload.get("result", payload)
    return [span for rs in result.get("resourceSpans", []) for ss in rs.get("scopeSpans", []) for span in ss.get("spans", [])]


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


def summarize(payload: dict | None) -> dict:
    spans = _spans(payload or {})
    if not spans:
        return {"spans": 0}
    starts = [int(s["startTimeUnixNano"]) for s in spans]
    ends = [int(s["endTimeUnixNano"]) for s in spans]
    servers = [s["name"] for s in spans if s.get("kind") in (2, "SPAN_KIND_SERVER")]
    errors = [s["name"] for s in spans if (s.get("status") or {}).get("code") in (2, "STATUS_CODE_ERROR")]
    return {
        "spans": len(spans),
        "http_requests": len(servers),
        "sql_spans": sum(1 for s in spans if s.get("kind") in (3, "SPAN_KIND_CLIENT")),
        "duration_ms": round((max(ends) - min(starts)) / 1e6, 1),
        "operations": sorted(set(servers)),
        "error_spans": errors,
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
        index.append({**rec, **summarize(payload), "file": file.name if payload else None,
                      "jaeger_ui": f"{ui_url}/trace/{rec['trace_id']}"})
    (out_dir / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = ["# Трассы BDD-сценариев (OpenTelemetry → Jaeger)", "",
             "Один сценарий = одна трасса (общий `traceparent` на все запросы сценария).", "",
             "| # | Фича | Сценарий | Статус | Trace ID | Спанов | HTTP | SQL | Длит., мс | Спанов с ошибкой | Файл |",
             "|---|---|---|---|---|---:|---:|---:|---:|---:|---|"]
    for n, r in enumerate(index, 1):
        lines.append(f"| {n} | {r['feature']} | {r['scenario']} | {r['status']} | `{r['trace_id']}` | {r['spans']} | "
                     f"{r.get('http_requests', 0)} | {r.get('sql_spans', 0)} | {r.get('duration_ms', '—')} | "
                     f"{len(r.get('error_spans', []))} | {r['file'] or '—'} |")
    lines += ["", "Открыть трассу: Jaeger UI → Search → Trace ID, или *Upload JSON* с файлом из этой папки."]
    (out_dir / "index.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Traces exported: {sum(1 for r in index if r['file'])}/{len(index)} -> {out_dir}")
