#!/usr/bin/env python3
"""LR6: telemetry overhead and monitoring cost of one run (testid) from Prometheus.

Output: reports/<testid>/overhead.json
  api.container      — CPU seconds / CPU % / RAM / disk writes of the API container (cAdvisor);
  api.direct         — CPU seconds measured inside the API for tracing (by stage) and logging
                       (by handler), spans, log records/bytes (self-metrics at /metrics);
  postgres           — CPU / RAM of the DB (tracing/logging should not change it);
  load_generator     — k6 container;
  monitoring         — prometheus / cadvisor / grafana / jaeger: CPU seconds, CPU %, RAM;
  prometheus_tsdb    — samples ingested per second, active series;
  jaeger             — spans accepted / refused.
Standard library only (runs in python:slim on the monitoring network).
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import urllib.parse
import urllib.request
from datetime import datetime

MON_SERVICES = ("prometheus", "cadvisor", "grafana", "jaeger")


class Prom:
    def __init__(self, base: str):
        self.base = base.rstrip("/")

    def _get(self, path: str, params: dict) -> list:
        url = f"{self.base}/api/v1/{path}?{urllib.parse.urlencode(params)}"
        with urllib.request.urlopen(url, timeout=60) as resp:
            payload = json.load(resp)
        if payload.get("status") != "success":
            raise RuntimeError(f"Prometheus error: {payload}")
        return payload["data"]["result"]

    def scalar(self, query: str, at: float) -> float | None:
        res = self._get("query", {"query": query, "time": at})
        if not res:
            return None
        value = float(res[0]["value"][1])
        return None if value != value else value

    def by_label(self, query: str, at: float, label: str) -> dict[str, float]:
        out = {}
        for row in self._get("query", {"query": query, "time": at}):
            value = float(row["value"][1])
            if value == value:
                out[row["metric"].get(label, "")] = value
        return out

    def series(self, query: str, start: float, end: float, step: int = 5) -> list[float]:
        res = self._get("query_range", {"query": query, "start": start, "end": end, "step": step})
        if not res:
            return []
        return [float(v) for _, v in res[0]["values"] if float(v) == float(v)]


def stats(values: list[float], digits: int = 2) -> dict | None:
    if not values:
        return None
    return {
        "min": round(min(values), digits), "max": round(max(values), digits),
        "avg": round(statistics.fmean(values), digits), "median": round(statistics.median(values), digits),
    }


def rnd(value: float | None, digits: int = 3) -> float | None:
    return None if value is None else round(value, digits)


def container(prom: Prom, sel: str, start: float, end: float, window: str, at: float) -> dict:
    cpu_s = prom.scalar(f"sum(increase(container_cpu_usage_seconds_total{{{sel}}}[{window}]))", at)
    return {
        "cpu_seconds": rnd(cpu_s),
        "cpu_pct_of_core": stats(prom.series(f"sum(rate(container_cpu_usage_seconds_total{{{sel}}}[10s])) * 100", start, end)),
        "ram_mib": stats(prom.series(f"sum(container_memory_working_set_bytes{{{sel}}}) / 1048576", start, end), 1),
        "disk_write_mib": rnd(prom.scalar(f"sum(increase(container_fs_writes_bytes_total{{{sel}}}[{window}])) / 1048576", at), 2),
        "net_tx_mib": rnd(prom.scalar(f"sum(increase(container_network_transmit_bytes_total{{{sel}}}[{window}])) / 1048576", at), 2),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--prometheus", default="http://prometheus:9090")
    ap.add_argument("--testid", required=True)
    ap.add_argument("--variant", required=True)
    ap.add_argument("--tracing", required=True)
    ap.add_argument("--logging", required=True)
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()

    prom = Prom(a.prometheus)
    start = datetime.fromisoformat(a.start.replace("Z", "+00:00")).timestamp()
    end = datetime.fromisoformat(a.end.replace("Z", "+00:00")).timestamp()
    duration = end - start
    window = f"{int(duration)}s"
    at = end
    tid = a.testid
    comp = lambda c: f'container_label_lab4_testid="{tid}",container_label_lab4_component="{c}"'  # noqa: E731

    api = container(prom, comp("api"), start, end, window, at)
    last = lambda metric, by: prom.by_label(  # noqa: E731
        f'sum by ({by}) (max_over_time({metric}{{testid="{tid}"}}[{int(duration) + 60}s]))', at + 10, by)
    tracing_cpu = last("studymate_tracing_cpu_seconds_total", "stage")
    logging_cpu = last("studymate_logging_cpu_seconds_total", "handler")
    spans = last("studymate_tracing_spans_total", "event")
    records = last("studymate_log_records_total", "level")
    log_bytes = last("studymate_log_bytes_total", "handler")
    export_failures = prom.scalar(
        f'sum(max_over_time(studymate_tracing_export_failures_total{{testid="{tid}"}}[{int(duration) + 60}s]))', at + 10)

    api_cpu = api["cpu_seconds"] or 0
    tracing_total = sum(tracing_cpu.values())
    logging_total = sum(logging_cpu.values())
    direct = {
        "tracing_cpu_seconds": {k: rnd(v, 4) for k, v in sorted(tracing_cpu.items())},
        "tracing_cpu_seconds_total": rnd(tracing_total, 4),
        "tracing_share_of_api_cpu_pct": rnd(tracing_total / api_cpu * 100, 2) if api_cpu else None,
        "spans": {k: int(v) for k, v in sorted(spans.items())},
        "span_export_failures": int(export_failures or 0),
        "logging_cpu_seconds": {k: rnd(v, 4) for k, v in sorted(logging_cpu.items())},
        "logging_cpu_seconds_total": rnd(logging_total, 4),
        "logging_share_of_api_cpu_pct": rnd(logging_total / api_cpu * 100, 2) if api_cpu else None,
        # Records are counted per handler (file + console); one record = 2 handler calls.
        "log_records_by_level": {k: int(v / 2) for k, v in sorted(records.items())},
        "log_mib_by_handler": {k: rnd(v / 1048576, 2) for k, v in sorted(log_bytes.items())},
    }

    monitoring = {}
    for svc in MON_SERVICES:
        sel = f'container_label_com_docker_compose_project="lab6_monitoring",container_label_com_docker_compose_service="{svc}"'
        monitoring[svc] = container(prom, sel, start, end, window, at)
    mon_cpu = sum((m["cpu_seconds"] or 0) for m in monitoring.values())
    mon_ram = sum(((m["ram_mib"] or {}).get("avg") or 0) for m in monitoring.values())
    monitoring_total = {
        "cpu_seconds": rnd(mon_cpu),
        "cpu_pct_of_core_avg": rnd(mon_cpu / duration * 100, 2) if duration else None,
        "ram_mib_avg": rnd(mon_ram, 1),
        "cpu_vs_api_pct": rnd(mon_cpu / api_cpu * 100, 1) if api_cpu else None,
    }

    report = {
        "testid": tid,
        "variant": a.variant,
        "tracing": a.tracing == "true",
        "logging": a.logging,
        "start": a.start,
        "end": a.end,
        "duration_s": round(duration),
        "api": {"container": api, "direct": direct},
        "postgres": container(prom, comp("postgres"), start, end, window, at),
        "load_generator_k6": container(prom, comp("k6"), start, end, window, at),
        "monitoring": monitoring,
        "monitoring_total": monitoring_total,
        "prometheus_tsdb": {
            "samples_per_s": rnd(prom.scalar(f"increase(prometheus_tsdb_head_samples_appended_total[{window}]) / {int(duration)}", at), 1),
            "head_series_max": rnd(prom.scalar(f"max_over_time(prometheus_tsdb_head_series[{window}])", at), 0),
        },
        "jaeger": {
            "spans_accepted": rnd(prom.scalar(f"sum(increase(otelcol_receiver_accepted_spans[{window}]))", at), 0),
            "spans_refused": rnd(prom.scalar(f"sum(increase(otelcol_receiver_refused_spans[{window}]))", at), 0),
        },
    }
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(json.dumps({"testid": tid, "api_cpu_s": api["cpu_seconds"], "tracing_cpu_s": direct["tracing_cpu_seconds_total"],
                      "logging_cpu_s": direct["logging_cpu_seconds_total"], "monitoring": monitoring_total}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
