#!/usr/bin/env python3
"""LR8: summary of the fixed-load test with the Telegram mock -> reports/<testid>/{telegram.json,report.md}.

Inputs: Prometheus (k6 remote write, cAdvisor, mock /metrics via docker SD), the LR4 summary.json of the
same run and notification counts from PostgreSQL (passed as JSON). Standard library only.
"""

from __future__ import annotations

import argparse
import json
import statistics
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

COMPONENTS = ("api", "telegram-worker", "telegram-mock", "postgres")


class Prom:
    def __init__(self, base: str):
        self.base = base.rstrip("/")

    def _get(self, path: str, params: dict) -> list:
        url = f"{self.base}/api/v1/{path}?{urllib.parse.urlencode(params)}"
        with urllib.request.urlopen(url, timeout=60) as resp:
            return json.load(resp)["data"]["result"]

    def by_label(self, query: str, at: float, label: str) -> dict[str, float]:
        return {
            r["metric"].get(label, ""): float(r["value"][1])
            for r in self._get("query", {"query": query, "time": at})
            if float(r["value"][1]) == float(r["value"][1])
        }

    def series(self, query: str, start: float, end: float) -> list[float]:
        res = self._get("query_range", {"query": query, "start": start, "end": end, "step": 5})
        return [float(v) for _, v in res[0]["values"] if float(v) == float(v)] if res else []


def avg(values: list[float]) -> float | None:
    return round(statistics.fmean(values), 2) if values else None


def resources(prom: Prom, testid: str, start: float, end: float) -> dict:
    out = {}
    for comp in COMPONENTS:
        sel = f'container_label_lab4_testid="{testid}",container_label_lab4_component="{comp}"'
        cpu = prom.series(f"sum(rate(container_cpu_usage_seconds_total{{{sel}}}[10s])) * 100", start, end)
        ram = prom.series(f"sum(container_memory_working_set_bytes{{{sel}}}) / 1048576", start, end)
        out[comp] = {
            "cpu_pct_avg": avg(cpu),
            "cpu_pct_max": round(max(cpu), 1) if cpu else None,
            "ram_mib_avg": avg(ram),
            "ram_mib_max": round(max(ram), 1) if ram else None,
        }
    return out


def mock_api(prom: Prom, testid: str, start: float, end: float) -> dict:
    window, at = f"{int(end - start)}s", end
    sel = f'testid="{testid}"'
    calls = prom.by_label(f"sum by (method) (increase(telegram_mock_requests_total{{{sel}}}[{window}]))", at, "method")
    codes = prom.by_label(f"sum by (code) (increase(telegram_mock_requests_total{{{sel}}}[{window}]))", at, "code")
    p95 = prom.by_label(
        "histogram_quantile(0.95, sum by (method, le) "
        f"(increase(telegram_mock_request_seconds_bucket{{{sel}}}[{window}])))",
        at,
        "method",
    )
    return {
        "calls_by_method": {k: round(v) for k, v in calls.items()},
        "responses_by_code": {k: round(v) for k, v in codes.items()},
        "p95_ms_by_method": {k: round(v * 1000, 1) for k, v in p95.items()},
        "send_message_per_s": round(calls.get("sendMessage", 0) / (end - start), 2),
    }


def markdown(testid: str, lr4: dict, tg: dict) -> str:
    c, lat = lr4.get("counters", {}), lr4.get("latency_ms", {}).get("by_operation", {})
    lines = [
        f"# ЛР 8 — фиксированная нагрузка с mock-сервером Telegram (`{testid}`)",
        "",
        f"* Пользователей: {lr4.get('max_vus')}, длительность: {lr4.get('duration_s')} с",
        f"* Запросов к API: {c.get('requests_total')}, отказов: {c.get('requests_failed')} "
        f"({c.get('failure_rate_pct')} %), средний RPS: {c.get('avg_rps')}",
        f"* Сессий студентов: {c.get('user_sessions_completed')}",
        "",
        "## Операции API (мс)",
        "",
        "| Операция | p50 | p95 | p99 | запросов |",
        "|---|---:|---:|---:|---:|",
    ]
    for name, q in sorted(lat.items()):
        lines.append(f"| {name} | {q.get('p50')} | {q.get('p95')} | {q.get('p99')} | {q.get('count')} |")
    m = tg["mock"]
    lines += [
        "",
        "## Telegram (mock в контуре)",
        "",
        f"* Вызовы Bot API: {m['calls_by_method']} · коды ответов: {m['responses_by_code']}",
        f"* p95 обработки mock (вкл. имитацию задержки Telegram {tg['mock_latency_ms']} мс): {m['p95_ms_by_method']}",
        f"* sendMessage/с: {m['send_message_per_s']}",
        f"* Уведомления в БД: {tg['notifications']}",
        "",
        "## Ресурсы (CPU % ядра · RAM МиБ, среднее / макс.)",
        "",
        "| Компонент | CPU ср. | CPU макс. | RAM ср. | RAM макс. |",
        "|---|---:|---:|---:|---:|",
    ]
    for comp, r in tg["resources"].items():
        lines.append(f"| {comp} | {r['cpu_pct_avg']} | {r['cpu_pct_max']} | {r['ram_mib_avg']} | {r['ram_mib_max']} |")
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--prometheus", default="http://prometheus:9090")
    ap.add_argument("--testid", required=True)
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    ap.add_argument("--notifications", required=True, help="JSON from PostgreSQL: [[kind, status, count], ...]")
    ap.add_argument("--mock-latency-ms", type=int, default=80)
    ap.add_argument("--dir", required=True)
    a = ap.parse_args()
    ts = lambda v: datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp()  # noqa: E731
    start, end = ts(a.start), ts(a.end)
    prom = Prom(a.prometheus)
    out_dir = Path(a.dir)
    lr4 = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
    tg = {
        "mock": mock_api(prom, a.testid, start, end),
        "resources": resources(prom, a.testid, start, end),
        "notifications": {f"{k}/{s}": n for k, s, n in json.loads(a.notifications)},
        "mock_latency_ms": a.mock_latency_ms,
    }
    (out_dir / "telegram.json").write_text(json.dumps(tg, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "report.md").write_text(markdown(a.testid, lr4, tg), encoding="utf-8")
    print(markdown(a.testid, lr4, tg))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
