#!/usr/bin/env python3
"""LR6: comparison report across runs — reports/comparison.{json,md,html}.

For every scenario (ramp/stress/soak) the latest run of each variant is taken
(base / trace / extlog / trace-extlog) and compared with `base`:
  * API: CPU seconds, CPU ms per request, CPU %, RAM, disk writes;
  * direct accounting inside the API: tracing CPU (create/end/export), logging CPU, spans, log volume;
  * A/B estimate: extra API CPU vs base, normalised per request;
  * quality of service: RPS, p50/p95/p99, failures;
  * monitoring cost: Prometheus, cAdvisor, Grafana, Jaeger (CPU, RAM) vs the API itself.
Standard library only.
"""

from __future__ import annotations

import argparse
import html
import json
from pathlib import Path

VARIANTS = ["base", "trace", "extlog", "trace-extlog"]
VARIANT_TITLE = {
    "base": "трассировка выкл. · логи по умолчанию",
    "trace": "трассировка вкл. · логи по умолчанию",
    "extlog": "трассировка выкл. · расширенные логи",
    "trace-extlog": "трассировка вкл. · расширенные логи",
}
SCENARIOS = ["ramp", "stress", "soak", "soakerr10", "soakerr20"]
SCENARIO_TITLE = {
    "ramp": "ramp — ступенчатый рост нагрузки",
    "stress": "stress — перегруз и восстановление",
    "soak": "soak — стабильная нагрузка",
    "soakerr10": "soak-err10 — стабильная нагрузка, 10 % ошибочных операций",
    "soakerr20": "soak-err20 — стабильная нагрузка, 20 % ошибочных операций",
}
MON = ["prometheus", "cadvisor", "grafana", "jaeger"]
COLORS = {"base": "#7f8c9a", "trace": "#3b82f6", "extlog": "#f59e0b", "trace-extlog": "#ef4444"}


def g(d: dict | None, *path, default=None):
    for key in path:
        if not isinstance(d, dict) or key not in d or d[key] is None:
            return default
        d = d[key]
    return d


def pct_delta(value, base):
    if value is None or base in (None, 0):
        return None
    return (value - base) / base * 100


def load_runs(root: Path) -> dict:
    runs: dict = {}
    for run_dir in sorted(root.glob("lab6-*")):
        overhead_file, summary_file = run_dir / "overhead.json", run_dir / "summary.json"
        if not overhead_file.exists():
            continue
        overhead = json.loads(overhead_file.read_text(encoding="utf-8"))
        summary = json.loads(summary_file.read_text(encoding="utf-8")) if summary_file.exists() else {}
        recovery_file = run_dir / "recovery.json"
        if recovery_file.exists():
            summary["recovery_simple"] = json.loads(recovery_file.read_text(encoding="utf-8"))
        scenario = run_dir.name.split("-")[1]
        runs.setdefault(scenario, {})[overhead["variant"]] = {
            "summary": summary,
            "overhead": overhead,
        }  # sorted: latest wins
    return runs


def row_for(run: dict) -> dict:
    s, o = run["summary"], run["overhead"]
    requests = g(s, "counters", "requests_total", default=0)
    api_cpu = g(o, "api", "container", "cpu_seconds")
    direct = g(o, "api", "direct", default={})
    return {
        "testid": o["testid"],
        "duration_s": o["duration_s"],
        "max_vus": s.get("max_vus"),
        "requests": requests,
        "failure_pct": g(s, "counters", "failure_rate_pct"),
        "rps_avg": g(s, "counters", "avg_rps"),
        "p50_ms": g(s, "latency_ms", "all", "p50"),
        "p95_ms": g(s, "latency_ms", "all", "p95"),
        "p99_ms": g(s, "latency_ms", "all", "p99"),
        "api_cpu_s": api_cpu,
        "api_cpu_ms_per_req": api_cpu * 1000 / requests if api_cpu and requests else None,
        "api_cpu_pct_avg": g(o, "api", "container", "cpu_pct_of_core", "avg"),
        "api_cpu_pct_max": g(o, "api", "container", "cpu_pct_of_core", "max"),
        "api_ram_avg": g(o, "api", "container", "ram_mib", "avg"),
        "api_ram_max": g(o, "api", "container", "ram_mib", "max"),
        "api_disk_write_mib": g(o, "api", "container", "disk_write_mib"),
        "tracing_cpu_s": direct.get("tracing_cpu_seconds_total"),
        "tracing_cpu_by_stage": direct.get("tracing_cpu_seconds", {}),
        "tracing_share_pct": direct.get("tracing_share_of_api_cpu_pct"),
        "spans": g(direct, "spans", "exported", default=0),
        "span_export_failures": direct.get("span_export_failures"),
        "logging_cpu_s": direct.get("logging_cpu_seconds_total"),
        "logging_share_pct": direct.get("logging_share_of_api_cpu_pct"),
        "log_records": sum((direct.get("log_records_by_level") or {}).values()),
        "log_mib_file": g(direct, "log_mib_by_handler", "file"),
        "postgres_cpu_s": g(o, "postgres", "cpu_seconds"),
        "postgres_ram_avg": g(o, "postgres", "ram_mib", "avg"),
        "jaeger_spans_accepted": g(o, "jaeger", "spans_accepted"),
        "prom_samples_per_s": g(o, "prometheus_tsdb", "samples_per_s"),
        "monitoring": {
            svc: {
                "cpu_s": g(o, "monitoring", svc, "cpu_seconds"),
                "cpu_pct_avg": g(o, "monitoring", svc, "cpu_pct_of_core", "avg"),
                "ram_avg": g(o, "monitoring", svc, "ram_mib", "avg"),
                "ram_max": g(o, "monitoring", svc, "ram_mib", "max"),
            }
            for svc in MON
        },
        "monitoring_total": o.get("monitoring_total", {}),
        "k6_cpu_s": g(o, "load_generator_k6", "cpu_seconds"),
        "invalid_ops_pct": g(s, "counters", "invalid_user_operations_pct"),
        "recovery_s": g(s, "recovery", "recovery_time_s"),
        "baseline_p95_ms": g(s, "recovery", "baseline_p95_ms"),
        "overload_p95_ms": g(s, "recovery", "overload_p95_ms"),
        "rec_simple_s": g(s, "recovery_simple", "recovery_from_overload_end_s"),
        "rec_after_vus_s": g(s, "recovery_simple", "recovery_after_vus_back_s"),
        "vus_drain_s": g(s, "recovery_simple", "vus_drain_s"),
    }


def _sub_or_none(value, base):
    return value - base if value and base else None


def add_deltas(row: dict, base: dict) -> None:
    row["delta_cpu_per_req_pct"] = pct_delta(row["api_cpu_ms_per_req"], base["api_cpu_ms_per_req"])
    row["delta_ram_avg_mib"] = _sub_or_none(row["api_ram_avg"], base["api_ram_avg"])
    row["delta_ram_avg_pct"] = pct_delta(row["api_ram_avg"], base["api_ram_avg"])
    row["delta_p95_pct"] = pct_delta(row["p95_ms"], base["p95_ms"])
    row["delta_rps_pct"] = pct_delta(row["rps_avg"], base["rps_avg"])
    # A/B: extra CPU of the API caused by the variant, at the variant's request count.
    per_req = _sub_or_none(row["api_cpu_ms_per_req"], base["api_cpu_ms_per_req"])
    row["ab_extra_cpu_s"] = per_req * row["requests"] / 1000 if per_req is not None else None


def build(runs: dict) -> dict:
    out: dict = {"scenarios": {}}
    for scenario in (s for s in SCENARIOS if s in runs):
        rows = {v: row_for(runs[scenario][v]) for v in VARIANTS if v in runs[scenario]}
        base = rows.get("base")
        for row in rows.values():
            if base:
                add_deltas(row, base)
        out["scenarios"][scenario] = rows
    return out


# ------------------------------------------------------------------------------ formatting
def f(value, digits=1, suffix="", signed=False):
    if value is None:
        return "—"
    text = f"{value:+.{digits}f}" if signed else f"{value:.{digits}f}"
    return text + suffix


def _md_main(rows: dict) -> list[str]:
    lines = [
        "| Вариант | Запросов | RPS | Отказы % | p95 мс | CPU API, с | CPU мс/запрос | Δ CPU/запрос | RAM API ср./макс. МБ | Δ RAM | Δ p95 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for v, r in rows.items():
        lines.append(
            f"| `{v}` | {r['requests']} | {f(r['rps_avg'])} | {f(r['failure_pct'], 2)} | {f(r['p95_ms'])} | "
            f"{f(r['api_cpu_s'])} | {f(r['api_cpu_ms_per_req'], 2)} | {f(r.get('delta_cpu_per_req_pct'), 1, ' %', True)} | "
            f"{f(r['api_ram_avg'])} / {f(r['api_ram_max'])} | {f(r.get('delta_ram_avg_mib'), 1, ' МБ', True)} | "
            f"{f(r.get('delta_p95_pct'), 1, ' %', True)} |"
        )
    return lines


def _or_text(value, text: str, digits: int = 1, suffix: str = "") -> str:
    return f(value, digits) + suffix if value is not None else text


def _md_stress(rows: dict) -> list[str]:
    lines = [
        "",
        "**Перегруз и восстановление.** Упрощённый критерий (`recovery.py`): от конца перегруза до момента, "
        "после которого 15 с подряд p95 ≤ 1 с и отказов < 1 %. Критерий ЛР 4 (30 с внутри фазы recovery, "
        "порог 1,5 × p95 baseline) в коротком профиле не успевает сработать — см. LAB6.md.",
        "",
        "| Вариант | p95 baseline, мс | p95 перегруз, мс | Снижение VU до базового, с | Восстановление от конца перегруза, с | после снижения VU, с | Критерий ЛР 4 |",
        "|---|---:|---:|---:|---:|---:|---|",
    ]
    for v, r in rows.items():
        lines.append(
            f"| `{v}` | {f(r['baseline_p95_ms'])} | {f(r['overload_p95_ms'])} | {f(r['vus_drain_s'], 0)} | "
            f"{_or_text(r['rec_simple_s'], 'не восстановился', 0)} | {f(r['rec_after_vus_s'], 0)} | "
            f"{_or_text(r['recovery_s'], 'не сработал', 1, ' с')} |"
        )
    return lines


def _md_invalid_ops(rows: dict) -> list[str]:
    return [
        "",
        "Доля внештатных операций пользователей: "
        + ", ".join(f"`{v}` {f(r['invalid_ops_pct'], 1, ' %')}" for v, r in rows.items())
        + " (ожидаемые 4xx, не считаются отказами).",
    ]


def _stages(by_stage: dict | None) -> str:
    if not by_stage:
        return "—"
    return " / ".join(f(by_stage.get(k), 2) for k in ("create", "end", "export"))


def _md_telemetry(rows: dict) -> list[str]:
    lines = [
        "",
        "**Телеметрия внутри API (прямой учёт) и оценка A/B**",
        "",
        "| Вариант | CPU трассировки, с (доля CPU API) | create / end / export, с | Спанов | CPU логирования, с (доля) | Записей лога | Лог-файл, МБ | Запись на диск, МБ | Доп. CPU vs base (A/B), с |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for v, r in rows.items():
        lines.append(
            f"| `{v}` | {f(r['tracing_cpu_s'], 2)} ({f(r['tracing_share_pct'], 1, ' %')}) | {_stages(r['tracing_cpu_by_stage'])} | "
            f"{r['spans']} | {f(r['logging_cpu_s'], 2)} ({f(r['logging_share_pct'], 1, ' %')}) | {r['log_records']} | "
            f"{f(r['log_mib_file'])} | {f(r['api_disk_write_mib'])} | {f(r.get('ab_extra_cpu_s'), 1, '', True)} |"
        )
    return lines


def _md_monitoring(rows: dict) -> list[str]:
    lines = [
        "",
        "**Ресурсы средств мониторинга за время прогона** (CPU % от одного ядра, среднее · RAM МБ, среднее)",
        "",
        "| Вариант | Prometheus | cAdvisor | Grafana | Jaeger | Итого CPU, с | Итого RAM, МБ | CPU мониторинга / CPU API | Сэмплов/с в TSDB | Спанов принято Jaeger |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for v, r in rows.items():
        m, mt = r["monitoring"], r["monitoring_total"]
        cells = " | ".join(f"{f(m[s]['cpu_pct_avg'])} % · {f(m[s]['ram_avg'], 0)}" for s in MON)
        lines.append(
            f"| `{v}` | {cells} | {f(mt.get('cpu_seconds'))} | {f(mt.get('ram_mib_avg'), 0)} | "
            f"{f(mt.get('cpu_vs_api_pct'), 1, ' %')} | {f(r['prom_samples_per_s'], 0)} | {f(r['jaeger_spans_accepted'], 0)} |"
        )
    return lines


def _md_scenario(scenario: str, rows: dict) -> list[str]:
    lines = [f"## {SCENARIO_TITLE[scenario]}", "", *_md_main(rows)]
    if scenario == "stress":
        lines += _md_stress(rows)
    if scenario.startswith("soakerr"):
        lines += _md_invalid_ops(rows)
    return [*lines, *_md_telemetry(rows), *_md_monitoring(rows), ""]


def markdown(data: dict) -> str:
    lines = [
        "# ЛР 6 — сравнение ресурсов: трассировка и логирование",
        "",
        "Источник: `reports/<testid>/summary.json` (ЛР 4) и `overhead.json` (ЛР 6). "
        "Для каждого сценария взят последний прогон каждого варианта; Δ — относительно `base`.",
        "",
    ]
    for scenario, rows in data["scenarios"].items():
        lines += _md_scenario(scenario, rows)
    lines += ["## Варианты", ""] + [f"* `{v}` — {t}" for v, t in VARIANT_TITLE.items()]
    return "\n".join(lines) + "\n"


def bars(title: str, values: dict[str, float | None], unit: str, digits: int = 2) -> str:
    present = {k: v for k, v in values.items() if v is not None}
    if not present:
        return ""
    top = max(present.values()) or 1
    width, bar_h, gap, label_w = 520, 22, 8, 150
    height = len(present) * (bar_h + gap) + 30
    parts = [
        f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="{html.escape(title)}">',
        f'<text x="0" y="14" class="t">{html.escape(title)}</text>',
    ]
    y = 26
    for k, v in present.items():
        w = (width - label_w - 70) * v / top
        parts.append(f'<text x="0" y="{y + 15}" class="l">{k}</text>')
        parts.append(f'<rect x="{label_w}" y="{y}" width="{w:.1f}" height="{bar_h}" rx="3" fill="{COLORS[k]}"/>')
        parts.append(f'<text x="{label_w + w + 6:.1f}" y="{y + 15}" class="v">{v:.{digits}f} {unit}</text>')
        y += bar_h + gap
    parts.append("</svg>")
    return "".join(parts)


def html_report(data: dict, md: str) -> str:
    charts = []
    for scenario, rows in data["scenarios"].items():
        charts.append(f"<h2>{html.escape(SCENARIO_TITLE[scenario])}</h2><div class='grid'>")
        charts.append(bars("CPU API на запрос", {v: r["api_cpu_ms_per_req"] for v, r in rows.items()}, "мс"))
        charts.append(bars("RAM API, среднее", {v: r["api_ram_avg"] for v, r in rows.items()}, "МБ", 0))
        charts.append(bars("Задержка p95", {v: r["p95_ms"] for v, r in rows.items()}, "мс", 0))
        charts.append(
            bars(
                "CPU трассировки + логирования (прямой учёт)",
                {v: (r["tracing_cpu_s"] or 0) + (r["logging_cpu_s"] or 0) for v, r in rows.items()},
                "с",
            )
        )
        charts.append(
            bars(
                "CPU мониторинга (Prometheus+cAdvisor+Grafana+Jaeger)",
                {v: r["monitoring_total"].get("cpu_seconds") for v, r in rows.items()},
                "с",
                1,
            )
        )
        charts.append(bars("Jaeger: CPU", {v: r["monitoring"]["jaeger"]["cpu_s"] for v, r in rows.items()}, "с", 1))
        charts.append("</div>")
    table_html = md_tables_to_html(md)
    return f"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>ЛР 6 — сравнение ресурсов</title>
<style>
:root{{color-scheme:light dark;--fg:#1f2328;--bg:#fff;--muted:#656d76;--line:#d0d7de}}
@media (prefers-color-scheme:dark){{:root{{--fg:#e6edf3;--bg:#0d1117;--muted:#9198a1;--line:#30363d}}}}
body{{font:14px/1.5 system-ui,sans-serif;color:var(--fg);background:var(--bg);max-width:1200px;margin:24px auto;padding:0 16px}}
table{{border-collapse:collapse;margin:8px 0 20px;font-variant-numeric:tabular-nums;font-size:13px}}
th,td{{border:1px solid var(--line);padding:4px 8px;text-align:right}} th:first-child,td:first-child{{text-align:left}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(480px,1fr));gap:12px 28px}}
svg{{width:100%;height:auto}} .t{{font-weight:600;fill:var(--fg);font-size:13px}} .l,.v{{fill:var(--fg);font-size:12px}}
code{{font-size:12px}} p{{color:var(--muted)}}
</style></head><body>
<h1>ЛР 6 — ресурсы приложения при разных настройках трассировки и логирования</h1>
<p>Сценарии ЛР 4 (k6), каждый вариант — свежий стенд; CPU/RAM контейнеров — cAdvisor, прямой учёт — счётчики внутри API.</p>
{"".join(charts)}
<h2>Таблицы</h2>{table_html}
</body></html>"""


def md_tables_to_html(md: str) -> str:
    out, table = [], []

    def flush():
        if table:
            head, *body = [r for r in table if not set(r.replace("|", "").strip()) <= set("-:")]
            cells = lambda r: [html.escape(c.strip()).replace("`", "") for c in r.strip("|").split("|")]  # noqa: E731
            out.append(
                "<table><tr>"
                + "".join(f"<th>{c}</th>" for c in cells(head))
                + "</tr>"
                + "".join("<tr>" + "".join(f"<td>{c}</td>" for c in cells(r)) + "</tr>" for r in body)
                + "</table>"
            )
            table.clear()

    for line in md.splitlines():
        if line.startswith("|"):
            table.append(line)
            continue
        flush()
        if line.startswith("## "):
            out.append(f"<h3>{html.escape(line[3:])}</h3>")
        elif line.startswith("**"):
            out.append(f"<p><b>{html.escape(line.strip('*'))}</b></p>")
    flush()
    return "".join(out)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--reports", default="reports")
    a = ap.parse_args()
    root = Path(a.reports)
    data = build(load_runs(root))
    md = markdown(data)
    (root / "comparison.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    (root / "comparison.md").write_text(md, encoding="utf-8")
    (root / "comparison.html").write_text(html_report(data, md), encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
