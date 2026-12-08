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
from datetime import UTC, datetime

P95_LIMIT_S, FAIL_LIMIT, HOLD_S, STEP = 1.0, 0.01, 15, 2


def series(base: str, expr: str, start: float, end: float) -> dict[float, float]:
    url = f"{base}/api/v1/query_range?" + urllib.parse.urlencode(
        {"query": expr, "start": start, "end": end, "step": STEP}
    )
    result = json.load(urllib.request.urlopen(url, timeout=60))["data"]["result"]
    return {float(t): float(v) for t, v in result[0]["values"] if float(v) == float(v)} if result else {}


def _iso(t: float | None) -> str | None:
    return datetime.fromtimestamp(t, UTC).isoformat() if t else None


def _to_ts(value: str) -> float:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()


def first_recovered(points: list[float], good: dict[float, bool]) -> float | None:
    """First point after which the state is good for HOLD_S seconds in a row."""
    for t in points:
        window = [u for u in points if t <= u <= t + HOLD_S]
        if window and window[-1] - t >= HOLD_S - STEP and all(good[u] for u in window):
            return t
    return None


def _diff(later: float | None, earlier: float | None) -> int | None:
    return round(later - earlier) if later and earlier else None


def analyse(prom: str, testid: str, base_vus: int, start: float, end: float) -> dict:
    sel = f'testid="{testid}",phase!="setup"'
    rec = series(prom, f'sum(rate(k6_http_reqs_total{{{sel},phase="recovery"}}[10s])) > 0', start, end)
    if not rec:
        return {"error": "phase recovery not found"}
    overload_end = min(rec)
    p95 = series(prom, f"histogram_quantile(0.95, sum(rate(k6_http_req_duration_seconds{{{sel}}}[10s])))", start, end)
    fail = series(
        prom,
        f'sum(rate(k6_http_reqs_total{{{sel},expected_response="false"}}[10s])) '
        f"/ sum(rate(k6_http_reqs_total{{{sel}}}[10s]))",
        start,
        end,
    )
    vus = series(prom, f'max(k6_vus{{testid="{testid}"}})', start, end)
    vus_back = next((t for t in sorted(vus) if t >= overload_end and vus[t] <= base_vus), None)
    points = [t for t in sorted(p95) if t >= overload_end]
    good = {t: p95[t] <= P95_LIMIT_S and fail.get(t, 0) < FAIL_LIMIT for t in points}
    return _summary(overload_end, vus_back, first_recovered(points, good), [p95[t] for t in points])


def _summary(overload_end: float, vus_back: float | None, recovered: float | None, p95_after: list[float]) -> dict:
    after_vus = _diff(recovered, vus_back)
    return {
        "criterion": f"p95 <= {P95_LIMIT_S * 1000:.0f} ms and failures < {FAIL_LIMIT * 100:.0f} % for {HOLD_S} s",
        "overload_end": _iso(overload_end),
        "vus_back_to_base": _iso(vus_back),
        "recovered_at": _iso(recovered),
        "recovery_from_overload_end_s": _diff(recovered, overload_end),
        "recovery_after_vus_back_s": max(0, after_vus) if after_vus is not None else None,
        "vus_drain_s": _diff(vus_back, overload_end),
        "peak_p95_ms": round(max(p95_after) * 1000) if p95_after else None,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--prometheus", default="http://prometheus:9090")
    ap.add_argument("--testid", required=True)
    ap.add_argument("--base-vus", type=int, required=True)
    ap.add_argument("--start", required=True)
    ap.add_argument("--end", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()
    out = analyse(a.prometheus, a.testid, a.base_vus, _to_ts(a.start), _to_ts(a.end))
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    print(json.dumps({"testid": a.testid, **out}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
