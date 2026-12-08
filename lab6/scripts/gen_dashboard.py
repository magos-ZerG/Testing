#!/usr/bin/env python3
"""Generates the LR6 Grafana dashboard: lab6/monitoring/grafana/dashboards/lab6.json.

Runs (testid) of different variants are selected together and drawn on the same panels:
API CPU/RAM, CPU per request, RPS, p95; tracing/logging CPU measured inside the API;
resources of the monitoring stack (Prometheus, cAdvisor, Grafana, Jaeger); recent traces.
Usage: python3 lab6/scripts/gen_dashboard.py
"""

import json
from pathlib import Path

DS = {"type": "prometheus", "uid": "lab4-prometheus"}
JDS = {"type": "jaeger", "uid": "lab6-jaeger"}
API = 'container_label_lab4_component="api",container_label_lab4_testid=~"$testid"'
MON = 'container_label_com_docker_compose_project="lab6_monitoring"'
panels, _id, _y = [], 0, 0


def nid():
    global _id
    _id += 1
    return _id


def tgt(expr, legend, ref="A"):
    return {"datasource": DS, "refId": ref, "expr": expr, "legendFormat": legend, "range": True, "editorMode": "code"}


def row(title):
    global _y
    panels.append(
        {
            "type": "row",
            "id": nid(),
            "title": title,
            "collapsed": False,
            "gridPos": {"h": 1, "w": 24, "x": 0, "y": _y},
            "panels": [],
        }
    )
    _y += 1


def ts(title, targets, unit, x, w=12, h=8, desc=""):
    panels.append(
        {
            "type": "timeseries",
            "id": nid(),
            "title": title,
            "description": desc,
            "datasource": DS,
            "gridPos": {"h": h, "w": w, "x": x, "y": _y},
            "targets": targets,
            "fieldConfig": {
                "defaults": {"unit": unit, "custom": {"lineWidth": 2, "fillOpacity": 8, "spanNulls": True}},
                "overrides": [],
            },
            "options": {
                "legend": {"displayMode": "table", "placement": "bottom", "calcs": ["mean", "max"]},
                "tooltip": {"mode": "multi", "sort": "desc"},
            },
        }
    )


def next_row(h=8):
    global _y
    _y += h


row("API: ресурсы и качество обслуживания по вариантам (testid = lab6-<сценарий>-<вариант>-<время>)")
ts(
    "CPU API, % ядра",
    [
        tgt(
            f"sum by (container_label_lab4_testid)(rate(container_cpu_usage_seconds_total{{{API}}}[10s])) * 100",
            "{{container_label_lab4_testid}}",
        )
    ],
    "percent",
    0,
)
ts(
    "RAM API (working set)",
    [
        tgt(
            f"sum by (container_label_lab4_testid)(container_memory_working_set_bytes{{{API}}})",
            "{{container_label_lab4_testid}}",
        )
    ],
    "bytes",
    12,
)
next_row()
ts(
    "CPU API на запрос, мс",
    [
        tgt(
            "1000 * sum by (testid)(label_replace(rate(container_cpu_usage_seconds_total{" + API + "}[30s]),"
            ' "testid", "$1", "container_label_lab4_testid", "(.*)"))'
            ' / sum by (testid)(rate(k6_http_reqs_total{testid=~"$testid"}[30s]))',
            "{{testid}}",
        )
    ],
    "ms",
    0,
    desc="Нормировка на число запросов: варианты сравнимы даже при разной пропускной способности",
)
ts(
    "RPS (k6)",
    [tgt('sum by (testid)(rate(k6_http_reqs_total{testid=~"$testid",phase!="setup"}[10s]))', "{{testid}}")],
    "reqps",
    12,
)
next_row()
ts(
    "Задержка p95 (лог. шкала)",
    [
        tgt(
            'histogram_quantile(0.95, sum by (testid)(rate(k6_http_req_duration_seconds{testid=~"$testid",phase!="setup"}[30s])))',
            "{{testid}}",
        )
    ],
    "s",
    0,
)
panels[-1]["fieldConfig"]["defaults"]["custom"]["scaleDistribution"] = {"type": "log", "log": 10}
ts(
    "Запись на диск API (логи)",
    [
        tgt(
            f"sum by (container_label_lab4_testid)(rate(container_fs_writes_bytes_total{{{API}}}[30s]))",
            "{{container_label_lab4_testid}}",
        )
    ],
    "Bps",
    12,
)
next_row()

row("Телеметрия внутри API: прямой учёт CPU (time.thread_time в обработчиках логов и в конвейере спанов)")
ts(
    "CPU трассировки по этапам, % ядра",
    [
        tgt(
            'sum by (testid, stage)(rate(studymate_tracing_cpu_seconds_total{testid=~"$testid"}[30s])) * 100',
            "{{stage}} · {{testid}}",
        )
    ],
    "percent",
    0,
    desc="create — создание спана, end — обработка завершения, export — сериализация и отправка OTLP",
)
ts(
    "CPU логирования по обработчикам, % ядра",
    [
        tgt(
            'sum by (testid, handler)(rate(studymate_logging_cpu_seconds_total{testid=~"$testid"}[30s])) * 100',
            "{{handler}} · {{testid}}",
        )
    ],
    "percent",
    12,
)
next_row()
ts(
    "Спанов в секунду (экспортировано)",
    [
        tgt(
            'sum by (testid)(rate(studymate_tracing_spans_total{testid=~"$testid",event="exported"}[30s]))',
            "{{testid}}",
        ),
        tgt('sum(rate(studymate_tracing_export_failures_total{testid=~"$testid"}[30s]))', "ошибки экспорта", "B"),
    ],
    "short",
    0,
)
ts(
    "Объём логов (файл), байт/с",
    [tgt('sum by (testid)(rate(studymate_log_bytes_total{testid=~"$testid",handler="file"}[30s]))', "{{testid}}")],
    "Bps",
    12,
)
next_row()

row("Средства мониторинга: сколько ресурсов они потребляют")
ts(
    "CPU мониторинга, % ядра",
    [
        tgt(
            f"sum by (container_label_com_docker_compose_service)(rate(container_cpu_usage_seconds_total{{{MON}}}[10s])) * 100",
            "{{container_label_com_docker_compose_service}}",
        )
    ],
    "percent",
    0,
)
ts(
    "RAM мониторинга",
    [
        tgt(
            f"sum by (container_label_com_docker_compose_service)(container_memory_working_set_bytes{{{MON}}})",
            "{{container_label_com_docker_compose_service}}",
        )
    ],
    "bytes",
    12,
)
next_row()
ts(
    "Jaeger: принято спанов/с",
    [
        tgt("sum(rate(otelcol_receiver_accepted_spans[30s]))", "принято"),
        tgt("sum(rate(otelcol_receiver_refused_spans[30s]))", "отклонено", "B"),
    ],
    "short",
    0,
)
ts(
    "Prometheus: сэмплов/с и активных рядов",
    [
        tgt("rate(prometheus_tsdb_head_samples_appended_total[30s])", "сэмплов/с"),
        tgt("prometheus_tsdb_head_series", "активных рядов", "B"),
    ],
    "short",
    12,
)
next_row()

row("Трассы (Jaeger)")
panels.append(
    {
        "type": "table",
        "id": nid(),
        "title": "Последние трассы studymate-api (клик по Trace ID — открыть трассу)",
        "datasource": JDS,
        "gridPos": {"h": 10, "w": 24, "x": 0, "y": _y},
        "targets": [{"datasource": JDS, "refId": "A", "queryType": "search", "service": "studymate-api", "limit": 50}],
    }
)
next_row(10)

dashboard = {
    "uid": "lab6-telemetry",
    "title": "ЛР 6 — трассировка, логирование и ресурсы",
    "editable": False,
    "time": {"from": "now-1h", "to": "now"},
    "refresh": "5s",
    "schemaVersion": 41,
    "tags": ["lab6"],
    "templating": {
        "list": [
            {
                "name": "testid",
                "label": "Прогоны",
                "type": "query",
                "datasource": DS,
                "query": {"query": 'label_values(k6_vus{testid=~"lab6-.*"}, testid)', "refId": "testid"},
                "definition": 'label_values(k6_vus{testid=~"lab6-.*"}, testid)',
                "multi": True,
                "includeAll": True,
                "current": {"text": "All", "value": "$__all"},
                "refresh": 2,
                "sort": 2,
            }
        ]
    },
    "panels": panels,
}
out = Path(__file__).resolve().parents[1] / "monitoring/grafana/dashboards/lab6.json"
out.write_text(json.dumps(dashboard, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
print(f"written {out} ({len(panels)} panels)")
