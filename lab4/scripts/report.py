#!/usr/bin/env python3
"""ЛР 4: итоговый JSON-отчёт по одному прогону (testid) из Prometheus.

Содержит:
  * счётчики запросов: всего / успешно / отказы / внештатные операции пользователей;
  * задержки: p50/p75/p90/p95/p99 + avg — в целом, по операциям, по числу пользователей;
  * гистограмму распределения задержек (фиксированные корзины);
  * пропускную способность (RPS): min / avg / median / p90 / p95 / p99 / max;
  * утилизацию ресурсов по компонентам (api, postgres): CPU %, RAM МиБ, диск чтение/запись, сеть —
    min / max / avg / median;
  * для stress-сценария — время восстановления после перегруза.
Только стандартная библиотека Python.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
from collections import defaultdict
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone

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
        "min": r(vs[0]), "max": r(vs[-1]), "avg": r(statistics.fmean(vs)), "median": r(statistics.median(vs)),
        "p90": r(pct(0.9)), "p95": r(pct(0.95)), "p99": r(pct(0.99)), "samples": len(vs),
    }


def iso_to_ts(value: str) -> float:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def find_bounds(prom: Prom, testid: str) -> tuple[float, float]:
    """Если границы не переданы — ищем по метрике k6_vus за последние 7 дней."""
    now = datetime.now(timezone.utc).timestamp()
    pts = prom.series(f'max(k6_vus{{testid="{testid}"}})', now - 7 * 86400, now, step=60)
    if not pts:
        raise SystemExit(f"testid {testid} не найден в Prometheus")
    return pts[0][0] - 120, pts[-1][0] + 60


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
    if a.start and a.end:
        start, end = iso_to_ts(a.start), iso_to_ts(a.end)
    else:
        start, end = find_bounds(prom, a.testid)
    rng = f"{int(end - start) + 30}s"
    at = end + 15
    sel = f'testid="{a.testid}",phase!="setup"'
    hist = f"last_over_time(k6_http_req_duration_seconds{{{sel}}}[{rng}])"
    ctr = lambda m, extra="": f"last_over_time({m}{{{sel}{extra}}}[{rng}])"  # noqa: E731

    # ---- счётчики
    total = prom.scalar(f"sum({ctr('k6_http_reqs_total')})", at) or 0
    ok = prom.scalar(f"sum({ctr('k6_http_reqs_total', ',expected_response=\"true\"')})", at) or 0
    invalid = prom.scalar(f"sum({ctr('k6_http_reqs_total', ',op_kind=\"invalid\"')})", at) or 0
    sessions = prom.scalar(f"sum({ctr('k6_lab4_sessions_total')})", at) or 0
    status_codes = prom.by_label(f"sum by (status)({ctr('k6_http_reqs_total', ',expected_response=\"false\"')})", at, "status")
    duration = end - start
    counters = {
        "requests_total": int(total),
        "requests_ok": int(ok),
        "requests_failed": int(total - ok),
        "failure_rate_pct": round((total - ok) / total * 100, 3) if total else None,
        "invalid_user_operations": int(invalid),
        "invalid_user_operations_pct": round(invalid / total * 100, 2) if total else None,
        "failed_by_status": {k or "timeout/network": int(v) for k, v in status_codes.items()},
        "user_sessions_completed": int(sessions),
        "avg_rps": round(total / duration, 2) if duration else None,
    }

    # ---- задержки (мс)
    def quantiles(group: str | None, extra_sel: str = "") -> dict:
        h = hist if not extra_sel else f"last_over_time(k6_http_req_duration_seconds{{{sel}{extra_sel}}}[{rng}])"
        by = f" by ({group})" if group else ""
        out: dict = {}
        for key, q in QUANTILES.items():
            res = prom.by_label(f"histogram_quantile({q}, sum{by}({h}))", at, group or "_")
            for g, v in res.items():
                out.setdefault(g, {})[key] = round(v * 1000, 2)
        for g, v in prom.by_label(f"histogram_avg(sum{by}({h}))", at, group or "_").items():
            out.setdefault(g, {})["avg"] = round(v * 1000, 2)
        for g, v in prom.by_label(f"histogram_count(sum{by}({h}))", at, group or "_").items():
            out.setdefault(g, {})["count"] = int(v)
        return out

    latency_all = quantiles(None).get("", {})
    latency_valid = quantiles(None, ',op_kind="valid"').get("", {})
    latency_ops = quantiles("name")
    latency_levels = quantiles("load_level")

    hist_rows = []
    for lo, hi in zip(BUCKETS_S, BUCKETS_S[1:]):
        hi_q = "+Inf" if hi == float("inf") else hi
        frac = prom.scalar(f'histogram_fraction({lo}, {hi_q}, sum({hist}))', at) or 0
        hist_rows.append({
            "range_ms": f"{lo * 1000:g}–{'∞' if hi == float('inf') else f'{hi * 1000:g}'}",
            "share_pct": round(frac * 100, 3),
            "count": round(frac * latency_all.get("count", 0)),
        })

    # ---- пропускная способность
    rps_series = prom.series(f"sum(rate(k6_http_reqs_total{{{sel}}}[10s]))", start, end)
    ok_rps_series = prom.series(f'sum(rate(k6_http_reqs_total{{{sel},expected_response="true"}}[10s]))', start, end)
    rps_levels = {}
    for lvl, n in prom.by_label(f"sum by (load_level)({ctr('k6_http_reqs_total')})", at, "load_level").items():
        rps_levels[lvl] = {"requests": int(n)}
    fail_levels = prom.by_label(
        f"sum by (load_level)({ctr('k6_http_reqs_total', ',expected_response=\"false\"')})", at, "load_level")
    for lvl in list(rps_levels):
        rps_levels[lvl]["failed"] = int(fail_levels.get(lvl, 0))
        n = rps_levels[lvl]["requests"]
        rps_levels[lvl]["failure_rate_pct"] = round(rps_levels[lvl]["failed"] / n * 100, 3) if n else None
        lvl_series = prom.series(
            f'sum(rate(k6_http_reqs_total{{{sel},load_level="{lvl}"}}[10s]))', start, end)
        rps_levels[lvl]["rps"] = stats([v for _, v in lvl_series if v > 0], 2)
        rps_levels[lvl]["latency_ms"] = latency_levels.get(lvl)

    # ---- ресурсы
    resources = {}
    for comp in COMPONENTS:
        c = f'container_label_lab4_testid="{a.testid}",container_label_lab4_component="{comp}"'
        q = {
            "cpu_pct_of_core": f"sum(rate(container_cpu_usage_seconds_total{{{c}}}[10s])) * 100",
            "ram_mib": f"sum(container_memory_working_set_bytes{{{c}}}) / 1048576",
            "rss_mib": f"sum(container_memory_rss{{{c}}}) / 1048576",
            "disk_read_kib_s": f"sum(rate(container_fs_reads_bytes_total{{{c}}}[10s])) / 1024",
            "disk_write_kib_s": f"sum(rate(container_fs_writes_bytes_total{{{c}}}[10s])) / 1024",
            "net_rx_kib_s": f"sum(rate(container_network_receive_bytes_total{{{c}}}[10s])) / 1024",
            "net_tx_kib_s": f"sum(rate(container_network_transmit_bytes_total{{{c}}}[10s])) / 1024",
        }
        comp_stats = {k: stats([v for _, v in prom.series(expr, start, end)], 2) for k, expr in q.items()}
        totals = {
            "disk_read_mib_total": prom.scalar(f"sum(increase(container_fs_reads_bytes_total{{{c}}}[{rng}])) / 1048576", at),
            "disk_write_mib_total": prom.scalar(f"sum(increase(container_fs_writes_bytes_total{{{c}}}[{rng}])) / 1048576", at),
        }
        comp_stats["totals"] = {k: (round(v, 2) if v is not None else None) for k, v in totals.items()}
        resources[comp] = comp_stats

    report = {
        "testid": a.testid,
        "scenario": a.scenario or a.testid.split("-")[0],
        "start": datetime.fromtimestamp(start, timezone.utc).isoformat(),
        "end": datetime.fromtimestamp(end, timezone.utc).isoformat(),
        "duration_s": round(duration),
        "max_vus": int(prom.scalar(f'max(max_over_time(k6_vus{{testid="{a.testid}"}}[{rng}]))', at) or 0),
        "counters": counters,
        "latency_ms": {"all": latency_all, "valid_operations": latency_valid, "by_operation": latency_ops},
        "latency_histogram": hist_rows,
        "throughput_rps": {"all": stats([v for _, v in rps_series], 2), "successful": stats([v for _, v in ok_rps_series], 2)},
        "by_load_level": dict(sorted(rps_levels.items(), key=lambda kv: int(kv[0]) if kv[0].isdigit() else -1)),
        "resources": resources,
    }

    if report["scenario"] == "stress":
        report["recovery"] = recovery(prom, sel, start, end)

    events = os.path.join(os.path.dirname(a.out), "app-events.jsonl")
    if os.path.exists(events):
        report["app"] = app_section(events)

    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(json.dumps({"testid": a.testid, "counters": counters, "latency_all_ms": latency_all,
                      "rps": report["throughput_rps"]["all"]}, ensure_ascii=False, indent=2))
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

    return {"count": len(vs), "min": round(vs[0], 1), "avg": round(statistics.fmean(vs), 1),
            **{name: round(pct(q), 1) for name, q in QUANTILES.items()}, "max": round(vs[-1], 1)}


def app_section(path: str) -> dict:
    """Мобильное приложение (полный флоу): шаги UI, HTTP на клиенте, холодный старт, ресурсы процесса."""
    steps, steps_lvl, step_fail = defaultdict(list), defaultdict(lambda: defaultdict(list)), defaultdict(int)
    http, http_fail, cold, cpu, rss, pss, java, native = defaultdict(list), defaultdict(int), [], [], [], [], [], []
    errors = defaultdict(int)
    with open(path, encoding="utf-8") as f:
        for line in f:
            e = json.loads(line)
            k = e["kind"]
            if k == "step":
                if e["ok"]:
                    steps[e["step"]].append(e["ms"])
                    steps_lvl[e.get("load_level", "0")][e["step"]].append(e["ms"])
                else:
                    step_fail[e["step"]] += 1
                    errors[f'{e["step"]}:{e.get("error") or "?"}'] += 1
            elif k == "http":
                key = f'{e["method"]} {e["path"]}'
                if e.get("ms") is not None and 0 < e["status"] < 500:
                    http[key].append(e["ms"])
                else:
                    http_fail[key] += 1
            elif k == "cold_start":
                cold.append(e["ms"])
            elif k == "res":
                cpu.append(e["cpu_pct"])
                rss.append(e["rss_mib"])
            elif k == "mem":
                pss += [e["pss_mib"]] if "pss_mib" in e else []
                java += [e["java_mib"]] if "java_mib" in e else []
                native += [e["native_mib"]] if "native_mib" in e else []
    ok_sessions = len(steps.get("session", []))
    failed_sessions = step_fail.get("session", 0)
    return {
        "sessions": {"ok": ok_sessions, "failed": failed_sessions,
                     "success_rate_pct": round(ok_sessions / (ok_sessions + failed_sessions) * 100, 2)
                     if ok_sessions + failed_sessions else None},
        "step_failures": dict(step_fail),
        "errors": dict(errors),
        "steps_ms": {k: exact_pct(v) for k, v in sorted(steps.items())},
        "steps_ms_by_load_level": {lvl: {k: exact_pct(v) for k, v in sorted(d.items())}
                                   for lvl, d in sorted(steps_lvl.items(), key=lambda kv: int(kv[0]) if kv[0].isdigit() else -1)},
        "http_client_ms": {k: exact_pct(v) for k, v in sorted(http.items())},
        "http_client_failures": dict(http_fail),
        "cold_start_ms": exact_pct(cold),
        "resources": {"cpu_pct_of_core": stats(cpu, 2), "rss_mib": stats(rss, 1), "pss_mib": stats(pss, 1),
                      "java_heap_mib": stats(java, 1), "native_heap_mib": stats(native, 1)},
    }


def recovery(prom: Prom, sel: str, start: float, end: float) -> dict:
    """Время восстановления: от конца перегруза до момента, когда p95 и доля отказов
    устойчиво (30 с подряд) вернулись к уровню baseline (p95 <= 1.5 x baseline, отказы < 1 %)."""
    def phase_window(phase: str) -> tuple[float, float] | None:
        pts = prom.series(f'sum(rate(k6_http_reqs_total{{{sel},phase="{phase}"}}[10s])) > 0', start, end, 2)
        return (pts[0][0], pts[-1][0]) if pts else None

    base_w, over_w, rec_w = phase_window("baseline"), phase_window("overload"), phase_window("recovery")
    if not (base_w and over_w and rec_w):
        return {"error": "phases not found"}
    base_rng = f"{int(base_w[1] - base_w[0])}s"
    base_p95 = prom.scalar(
        f'histogram_quantile(0.95, sum(increase(k6_http_req_duration_seconds{{{sel},phase="baseline"}}[{base_rng}])))',
        base_w[1]) or 0
    p95 = dict(prom.series(f"histogram_quantile(0.95, sum(rate(k6_http_req_duration_seconds{{{sel}}}[10s])))", rec_w[0], rec_w[1], 2))
    fail = dict(prom.series(
        f'sum(rate(k6_http_reqs_total{{{sel},expected_response="false"}}[10s])) / sum(rate(k6_http_reqs_total{{{sel}}}[10s]))',
        rec_w[0], rec_w[1], 2))
    limit = max(base_p95 * 1.5, 0.05)
    good_since = None
    recovered_at = None
    for t in sorted(p95):
        good = p95[t] <= limit and fail.get(t, 0) < 0.01
        if good and good_since is None:
            good_since = t
        elif not good:
            good_since = None
        if good_since is not None and t - good_since >= 30:
            recovered_at = good_since
            break
    over_p95 = prom.scalar(
        f'histogram_quantile(0.95, sum(increase(k6_http_req_duration_seconds{{{sel},phase="overload"}}[{int(over_w[1] - over_w[0])}s])))',
        over_w[1])
    return {
        "baseline_p95_ms": round(base_p95 * 1000, 2),
        "overload_p95_ms": round(over_p95 * 1000, 2) if over_p95 else None,
        "recovered_threshold_p95_ms": round(limit * 1000, 2),
        "overload_end": datetime.fromtimestamp(over_w[1], timezone.utc).isoformat(),
        "recovered_at": datetime.fromtimestamp(recovered_at, timezone.utc).isoformat() if recovered_at else None,
        "recovery_time_s": round(recovered_at - rec_w[0], 1) if recovered_at else None,
    }


if __name__ == "__main__":
    sys.exit(main())
