#!/usr/bin/env python3
"""ЛР 4: итоговый JSON-отчёт по одному прогону (testid) из Prometheus.

Содержит:
  * счётчики запросов: всего / успешно / отказы / внештатные операции пользователей;
  * задержки: p50/p75/p90/p95/p99 + avg — в целом, по операциям, по числу пользователей;
  * гистограмму распределения задержек (фиксированные корзины);
  * пропускную способность (RPS): min / avg / median / p90 / p95 / p99 / max;
  * утилизацию ресурсов по компонентам (api, postgres): CPU %, RAM МБ, диск чтение/запись, сеть —
    min / max / avg / median;
  * для stress-сценария — время восстановления после перегруза.
Только стандартная библиотека Python.
"""

from __future__ import annotations

import argparse
import itertools
import json
import os
import statistics
import sys
import urllib.parse
import urllib.request
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime

QUANTILES = {"p50": 0.5, "p75": 0.75, "p90": 0.9, "p95": 0.95, "p99": 0.99}
BUCKETS_S = [0, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, float("inf")]
COMPONENTS = ("api", "postgres")
STEP = 5  # секунд — шаг рядов для статистик по времени


class Prom:
    def __init__(self, base: str):
        self.base = base.rstrip("/")

    def _get(self, path: str, params: dict) -> list:
        url = f"{self.base}/api/v1/{path}?{urllib.parse.urlencode(params)}"
        with urllib.request.urlopen(url, timeout=60) as resp:
            payload = json.load(resp)
        if payload.get("status") != "success":
            raise RuntimeError(f"Prometheus error for {params}: {payload}")
        return payload["data"]["result"]

    def instant(self, query: str, at: float) -> list:
        return self._get("query", {"query": query, "time": at})

    def scalar(self, query: str, at: float) -> float | None:
        res = self.instant(query, at)
        if not res:
            return None
        val = float(res[0]["value"][1])
        return None if val != val else val  # NaN -> None

    def by_label(self, query: str, at: float, label: str) -> dict[str, float]:
        out = {}
        for row in self.instant(query, at):
            val = float(row["value"][1])
            if val == val:
                out[row["metric"].get(label, "")] = val
        return out

    def series(self, query: str, start: float, end: float, step: int = STEP) -> list[tuple[float, float]]:
        res = self._get("query_range", {"query": query, "start": start, "end": end, "step": step})
        if not res:
            return []
        return [(float(t), float(v)) for t, v in res[0]["values"] if float(v) == float(v)]


def stats(values: list[float], digits: int = 3) -> dict | None:
    if not values:
        return None
    vs = sorted(values)

    def pct(p: float) -> float:
        k = (len(vs) - 1) * p
        lo, hi = int(k), min(int(k) + 1, len(vs) - 1)
        return vs[lo] + (vs[hi] - vs[lo]) * (k - lo)

    r = lambda x: round(x, digits)  # noqa: E731
    return {
        "min": r(vs[0]),
        "max": r(vs[-1]),
        "avg": r(statistics.fmean(vs)),
        "median": r(statistics.median(vs)),
        "p90": r(pct(0.9)),
        "p95": r(pct(0.95)),
        "p99": r(pct(0.99)),
        "samples": len(vs),
    }


def iso_to_ts(value: str) -> float:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def find_bounds(prom: Prom, testid: str) -> tuple[float, float]:
    """Если границы не переданы — ищем по метрике k6_vus за последние 7 дней."""
    now = datetime.now(UTC).timestamp()
    pts = prom.series(f'max(k6_vus{{testid="{testid}"}})', now - 7 * 86400, now, step=60)
    if not pts:
        raise SystemExit(f"testid {testid} не найден в Prometheus")
    return pts[0][0] - 120, pts[-1][0] + 60


@dataclass
class Run:
    """Query context of one run: selectors and the instant at which totals are read."""

    prom: Prom
    testid: str
    start: float
    end: float

    @property
    def rng(self) -> str:
        return f"{int(self.end - self.start) + 30}s"

    @property
    def at(self) -> float:
        return self.end + 15

    @property
    def sel(self) -> str:
        return f'testid="{self.testid}",phase!="setup"'

    def hist(self, extra_sel: str = "") -> str:
        return f"last_over_time(k6_http_req_duration_seconds{{{self.sel}{extra_sel}}}[{self.rng}])"

    def ctr(self, metric: str, extra: str = "") -> str:
        return f"last_over_time({metric}{{{self.sel}{extra}}}[{self.rng}])"


def _pct(part: float, total: float, digits: int) -> float | None:
    return round(part / total * 100, digits) if total else None


def counters_section(run: Run) -> dict:
    prom, at = run.prom, run.at
    total = prom.scalar(f"sum({run.ctr('k6_http_reqs_total')})", at) or 0
    ok = prom.scalar(f"sum({run.ctr('k6_http_reqs_total', ',expected_response="true"')})", at) or 0
    invalid = prom.scalar(f"sum({run.ctr('k6_http_reqs_total', ',op_kind="invalid"')})", at) or 0
    sessions = prom.scalar(f"sum({run.ctr('k6_lab4_sessions_total')})", at) or 0
    status_codes = prom.by_label(
        f"sum by (status)({run.ctr('k6_http_reqs_total', ',expected_response="false"')})", at, "status"
    )
    duration = run.end - run.start
    return {
        "requests_total": int(total),
        "requests_ok": int(ok),
        "requests_failed": int(total - ok),
        "failure_rate_pct": _pct(total - ok, total, 3),
        "invalid_user_operations": int(invalid),
        "invalid_user_operations_pct": _pct(invalid, total, 2),
        "failed_by_status": {k or "timeout/network": int(v) for k, v in status_codes.items()},
        "user_sessions_completed": int(sessions),
        "avg_rps": round(total / duration, 2) if duration else None,
    }


def quantiles(run: Run, group: str | None, extra_sel: str = "") -> dict:
    """Latency (ms): p50..p99, avg and count — overall or by a label."""
    h = run.hist(extra_sel)
    by = f" by ({group})" if group else ""
    label = group or "_"
    out: dict = {}
    for key, q in QUANTILES.items():
        for g, v in run.prom.by_label(f"histogram_quantile({q}, sum{by}({h}))", run.at, label).items():
            out.setdefault(g, {})[key] = round(v * 1000, 2)
    for g, v in run.prom.by_label(f"histogram_avg(sum{by}({h}))", run.at, label).items():
        out.setdefault(g, {})["avg"] = round(v * 1000, 2)
    for g, v in run.prom.by_label(f"histogram_count(sum{by}({h}))", run.at, label).items():
        out.setdefault(g, {})["count"] = int(v)
    return out


def histogram_section(run: Run, total_count: int) -> list[dict]:
    rows = []
    for lo, hi in itertools.pairwise(BUCKETS_S):
        hi_q = "+Inf" if hi == float("inf") else hi
        frac = run.prom.scalar(f"histogram_fraction({lo}, {hi_q}, sum({run.hist()}))", run.at) or 0
        rows.append(
            {
                "range_ms": f"{lo * 1000:g}–{'∞' if hi == float('inf') else f'{hi * 1000:g}'}",
                "share_pct": round(frac * 100, 3),
                "count": round(frac * total_count),
            }
        )
    return rows


def by_load_level_section(run: Run, latency_levels: dict) -> dict:
    prom, at = run.prom, run.at
    levels = {
        lvl: {"requests": int(n)}
        for lvl, n in prom.by_label(f"sum by (load_level)({run.ctr('k6_http_reqs_total')})", at, "load_level").items()
    }
    fail_levels = prom.by_label(
        f"sum by (load_level)({run.ctr('k6_http_reqs_total', ',expected_response="false"')})", at, "load_level"
    )
    for lvl, row in levels.items():
        row["failed"] = int(fail_levels.get(lvl, 0))
        row["failure_rate_pct"] = _pct(row["failed"], row["requests"], 3)
        lvl_series = prom.series(
            f'sum(rate(k6_http_reqs_total{{{run.sel},load_level="{lvl}"}}[10s]))', run.start, run.end
        )
        row["rps"] = stats([v for _, v in lvl_series if v > 0], 2)
        row["latency_ms"] = latency_levels.get(lvl)
    return dict(sorted(levels.items(), key=lambda kv: int(kv[0]) if kv[0].isdigit() else -1))


def _round_or_none(value: float | None) -> float | None:
    return round(value, 2) if value is not None else None


def component_resources(run: Run, comp: str) -> dict:
    c = f'container_label_lab4_testid="{run.testid}",container_label_lab4_component="{comp}"'
    q = {
        "cpu_pct_of_core": f"sum(rate(container_cpu_usage_seconds_total{{{c}}}[10s])) * 100",
        "ram_mib": f"sum(container_memory_working_set_bytes{{{c}}}) / 1048576",
        "rss_mib": f"sum(container_memory_rss{{{c}}}) / 1048576",
        "disk_read_kib_s": f"sum(rate(container_fs_reads_bytes_total{{{c}}}[10s])) / 1024",
        "disk_write_kib_s": f"sum(rate(container_fs_writes_bytes_total{{{c}}}[10s])) / 1024",
        "net_rx_kib_s": f"sum(rate(container_network_receive_bytes_total{{{c}}}[10s])) / 1024",
        "net_tx_kib_s": f"sum(rate(container_network_transmit_bytes_total{{{c}}}[10s])) / 1024",
    }
    comp_stats: dict = {k: stats([v for _, v in run.prom.series(expr, run.start, run.end)], 2) for k, expr in q.items()}
    totals = {
        "disk_read_mib_total": run.prom.scalar(
            f"sum(increase(container_fs_reads_bytes_total{{{c}}}[{run.rng}])) / 1048576", run.at
        ),
        "disk_write_mib_total": run.prom.scalar(
            f"sum(increase(container_fs_writes_bytes_total{{{c}}}[{run.rng}])) / 1048576", run.at
        ),
    }
    comp_stats["totals"] = {k: _round_or_none(v) for k, v in totals.items()}
    return comp_stats


def series_stats(run: Run, expr: str) -> dict | None:
    return stats([v for _, v in run.prom.series(expr, run.start, run.end)], 2)


def build_report(run: Run, scenario: str) -> dict:
    latency_all = quantiles(run, None).get("", {})
    return {
        "testid": run.testid,
        "scenario": scenario,
        "start": datetime.fromtimestamp(run.start, UTC).isoformat(),
        "end": datetime.fromtimestamp(run.end, UTC).isoformat(),
        "duration_s": round(run.end - run.start),
        "max_vus": int(run.prom.scalar(f'max(max_over_time(k6_vus{{testid="{run.testid}"}}[{run.rng}]))', run.at) or 0),
        "counters": counters_section(run),
        "latency_ms": {
            "all": latency_all,
            "valid_operations": quantiles(run, None, ',op_kind="valid"').get("", {}),
            "by_operation": quantiles(run, "name"),
        },
        "latency_histogram": histogram_section(run, latency_all.get("count", 0)),
        "throughput_rps": {
            "all": series_stats(run, f"sum(rate(k6_http_reqs_total{{{run.sel}}}[10s]))"),
            "successful": series_stats(
                run, f'sum(rate(k6_http_reqs_total{{{run.sel},expected_response="true"}}[10s]))'
            ),
        },
        "by_load_level": by_load_level_section(run, quantiles(run, "load_level")),
        "resources": {comp: component_resources(run, comp) for comp in COMPONENTS},
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--prometheus", default="http://127.0.0.1:9090")
    ap.add_argument("--testid", required=True)
    ap.add_argument("--start")
    ap.add_argument("--end")
    ap.add_argument("--out", required=True)
    ap.add_argument("--scenario", help="ramp|stress|soak; default: first part of testid (LR4 naming)")
    a = ap.parse_args()

    prom = Prom(a.prometheus)
    start, end = (iso_to_ts(a.start), iso_to_ts(a.end)) if a.start and a.end else find_bounds(prom, a.testid)
    run = Run(prom, a.testid, start, end)
    report = build_report(run, a.scenario or a.testid.split("-")[0])
    if report["scenario"] == "stress":
        report["recovery"] = recovery(prom, run.sel, start, end)
    events = os.path.join(os.path.dirname(a.out), "app-events.jsonl")
    if os.path.exists(events):
        report["app"] = app_section(events)

    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(
        json.dumps(
            {
                "testid": a.testid,
                "counters": report["counters"],
                "latency_all_ms": report["latency_ms"]["all"],
                "rps": report["throughput_rps"]["all"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    print(f"report: {a.out}")
    return 0


def exact_pct(values: list[float]) -> dict | None:
    """Точные перцентили по сырым значениям (мс)."""
    if not values:
        return None
    vs = sorted(values)

    def pct(p: float) -> float:
        k = (len(vs) - 1) * p
        lo, hi = int(k), min(int(k) + 1, len(vs) - 1)
        return vs[lo] + (vs[hi] - vs[lo]) * (k - lo)

    return {
        "count": len(vs),
        "min": round(vs[0], 1),
        "avg": round(statistics.fmean(vs), 1),
        **{name: round(pct(q), 1) for name, q in QUANTILES.items()},
        "max": round(vs[-1], 1),
    }


def _level_key(kv) -> int:
    return int(kv[0]) if kv[0].isdigit() else -1


class AppEvents:
    """Accumulates app-events.jsonl of the Android full flow (one handler per event kind)."""

    def __init__(self) -> None:
        self.steps: dict = defaultdict(list)
        self.steps_lvl: dict = defaultdict(lambda: defaultdict(list))
        self.step_fail: dict = defaultdict(int)
        self.errors: dict = defaultdict(int)
        self.http: dict = defaultdict(list)
        self.http_fail: dict = defaultdict(int)
        self.series: dict = defaultdict(list)  # cold, cpu, rss, pss, java, native

    def add(self, e: dict) -> None:
        handler = getattr(self, f"_on_{e['kind']}", None)
        if handler is not None:
            handler(e)

    def _on_step(self, e: dict) -> None:
        if e["ok"]:
            self.steps[e["step"]].append(e["ms"])
            self.steps_lvl[e.get("load_level", "0")][e["step"]].append(e["ms"])
        else:
            self.step_fail[e["step"]] += 1
            self.errors[f"{e['step']}:{e.get('error') or '?'}"] += 1

    def _on_http(self, e: dict) -> None:
        key = f"{e['method']} {e['path']}"
        if e.get("ms") is not None and 0 < e["status"] < 500:
            self.http[key].append(e["ms"])
        else:
            self.http_fail[key] += 1

    def _on_cold_start(self, e: dict) -> None:
        self.series["cold"].append(e["ms"])

    def _on_res(self, e: dict) -> None:
        self.series["cpu"].append(e["cpu_pct"])
        self.series["rss"].append(e["rss_mib"])

    def _on_mem(self, e: dict) -> None:
        for name in ("pss", "java", "native"):
            if f"{name}_mib" in e:
                self.series[name].append(e[f"{name}_mib"])

    def sessions(self) -> dict:
        ok, failed = len(self.steps.get("session", [])), self.step_fail.get("session", 0)
        return {
            "ok": ok,
            "failed": failed,
            "success_rate_pct": round(ok / (ok + failed) * 100, 2) if ok + failed else None,
        }

    def summary(self) -> dict:
        s = self.series
        return {
            "sessions": self.sessions(),
            "step_failures": dict(self.step_fail),
            "errors": dict(self.errors),
            "steps_ms": {k: exact_pct(v) for k, v in sorted(self.steps.items())},
            "steps_ms_by_load_level": {
                lvl: {k: exact_pct(v) for k, v in sorted(d.items())}
                for lvl, d in sorted(self.steps_lvl.items(), key=_level_key)
            },
            "http_client_ms": {k: exact_pct(v) for k, v in sorted(self.http.items())},
            "http_client_failures": dict(self.http_fail),
            "cold_start_ms": exact_pct(s["cold"]),
            "resources": {
                "cpu_pct_of_core": stats(s["cpu"], 2),
                "rss_mib": stats(s["rss"], 1),
                "pss_mib": stats(s["pss"], 1),
                "java_heap_mib": stats(s["java"], 1),
                "native_heap_mib": stats(s["native"], 1),
            },
        }


def app_section(path: str) -> dict:
    """Мобильное приложение (полный флоу): шаги UI, HTTP на клиенте, холодный старт, ресурсы процесса."""
    events = AppEvents()
    with open(path, encoding="utf-8") as f:
        for line in f:
            events.add(json.loads(line))
    return events.summary()


def _first_stable_good(p95: dict, fail: dict, limit: float, hold_s: float = 30) -> float | None:
    """Start of the first interval of hold_s seconds where p95 <= limit and failures < 1 %."""
    good_since = None
    for t in sorted(p95):
        good = p95[t] <= limit and fail.get(t, 0) < 0.01
        if not good:
            good_since = None
            continue
        if good_since is None:
            good_since = t
        if t - good_since >= hold_s:
            return good_since
    return None


def _phase_p95(prom: Prom, sel: str, phase: str, window: tuple[float, float]) -> float | None:
    rng = f"{int(window[1] - window[0])}s"
    return prom.scalar(
        f'histogram_quantile(0.95, sum(increase(k6_http_req_duration_seconds{{{sel},phase="{phase}"}}[{rng}])))',
        window[1],
    )


def _iso(ts: float | None) -> str | None:
    return datetime.fromtimestamp(ts, UTC).isoformat() if ts else None


def recovery(prom: Prom, sel: str, start: float, end: float) -> dict:
    """Время восстановления: от конца перегруза до момента, когда p95 и доля отказов
    устойчиво (30 с подряд) вернулись к уровню baseline (p95 <= 1.5 x baseline, отказы < 1 %)."""

    def phase_window(phase: str) -> tuple[float, float] | None:
        pts = prom.series(f'sum(rate(k6_http_reqs_total{{{sel},phase="{phase}"}}[10s])) > 0', start, end, 2)
        return (pts[0][0], pts[-1][0]) if pts else None

    base_w, over_w, rec_w = phase_window("baseline"), phase_window("overload"), phase_window("recovery")
    if not (base_w and over_w and rec_w):
        return {"error": "phases not found"}
    base_p95 = _phase_p95(prom, sel, "baseline", base_w) or 0
    p95 = dict(
        prom.series(
            f"histogram_quantile(0.95, sum(rate(k6_http_req_duration_seconds{{{sel}}}[10s])))", rec_w[0], rec_w[1], 2
        )
    )
    fail = dict(
        prom.series(
            f'sum(rate(k6_http_reqs_total{{{sel},expected_response="false"}}[10s]))'
            f" / sum(rate(k6_http_reqs_total{{{sel}}}[10s]))",
            rec_w[0],
            rec_w[1],
            2,
        )
    )
    limit = max(base_p95 * 1.5, 0.05)
    recovered_at = _first_stable_good(p95, fail, limit)
    over_p95 = _phase_p95(prom, sel, "overload", over_w)
    return {
        "baseline_p95_ms": round(base_p95 * 1000, 2),
        "overload_p95_ms": round(over_p95 * 1000, 2) if over_p95 else None,
        "recovered_threshold_p95_ms": round(limit * 1000, 2),
        "overload_end": _iso(over_w[1]),
        "recovered_at": _iso(recovered_at),
        "recovery_time_s": round(recovered_at - rec_w[0], 1) if recovered_at else None,
    }


if __name__ == "__main__":
    sys.exit(main())
