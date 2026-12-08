#!/usr/bin/env python3
"""LR6: simplified recovery time of a stress run -> reports/<testid>/recovery.json.

Why not the LR4 algorithm: in overload requests hang until the 30 s timeout, and k6 lowers the
VU count only when those iterations finish (~35 s). With a short recovery phase the LR4 window
(30 s of good samples inside the recovery phase) does not fit, although the API recovers quickly.

Criterion here (whole run, 2 s step, 10 s rate window):
  overload_end   — first moment with requests of phase "recovery" (load profile switches to BASE_VUS);
  vus_back       — first moment after it when active VUs <= BASE_VUS;
  recovered_at   — first moment >= overload_end after which p95 <= 1 s AND failures < 1 %
                   hold for 15 s in a row.
Standard library only.
"""
import argparse
import json
import urllib.parse
import urllib.request
from datetime import datetime, timezone

P95_LIMIT_S, FAIL_LIMIT, HOLD_S, STEP = 1.0, 0.01, 15, 2


def series(base: str, expr: str, start: float, end: float) -> dict[float, float]:
    url = f"{base}/api/v1/query_range?" + urllib.parse.urlencode({"query": expr, "start": start, "end": end, "step": STEP})
    result = json.load(urllib.request.urlopen(url, timeout=60))["data"]["result"]
    return {float(t): float(v) for t, v in result[0]["values"] if float(v) == float(v)} if result else {}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--prometheus", default="http://prometheus:9090")
    ap.add_argument("--testid", required=True)
    ap.add_argument("--base-vus", type=int, required=True)
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    ts = lambda s: datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()  # noqa: E731
    start, end = ts(a.start), ts(a.end)
    sel = f'testid="{a.testid}",phase!="setup"'
    rec = series(a.prometheus, f'sum(rate(k6_http_reqs_total{{{sel},phase="recovery"}}[10s])) > 0', start, end)
    if not rec:
        out = {"error": "phase recovery not found"}
    else:
        overload_end = min(rec)
        p95 = series(a.prometheus, f"histogram_quantile(0.95, sum(rate(k6_http_req_duration_seconds{{{sel}}}[10s])))", start, end)
        fail = series(a.prometheus, f'sum(rate(k6_http_reqs_total{{{sel},expected_response="false"}}[10s])) '
                                    f'/ sum(rate(k6_http_reqs_total{{{sel}}}[10s]))', start, end)
        vus = series(a.prometheus, f'max(k6_vus{{testid="{a.testid}"}})', start, end)
        vus_back = next((t for t in sorted(vus) if t >= overload_end and vus[t] <= a.base_vus), None)
        points = [t for t in sorted(p95) if t >= overload_end]
        good = {t: p95[t] <= P95_LIMIT_S and fail.get(t, 0) < FAIL_LIMIT for t in points}
        recovered = None
        for t in points:
            window = [u for u in points if t <= u <= t + HOLD_S]
            if window and window[-1] - t >= HOLD_S - STEP and all(good[u] for u in window):
                recovered = t
                break
        iso = lambda t: datetime.fromtimestamp(t, timezone.utc).isoformat() if t else None  # noqa: E731
        out = {
            "criterion": f"p95 <= {P95_LIMIT_S * 1000:.0f} ms and failures < {FAIL_LIMIT * 100:.0f} % for {HOLD_S} s",
            "overload_end": iso(overload_end),
            "vus_back_to_base": iso(vus_back),
            "recovered_at": iso(recovered),
            "recovery_from_overload_end_s": round(recovered - overload_end) if recovered else None,
            "recovery_after_vus_back_s": max(0, round(recovered - vus_back)) if recovered and vus_back else None,
            "vus_drain_s": round(vus_back - overload_end) if vus_back else None,
            "peak_p95_ms": round(max(p95[t] for t in points) * 1000) if points else None,
        }
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(json.dumps({"testid": a.testid, **out}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
