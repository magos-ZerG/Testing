#!/usr/bin/env python3
"""Генерирует дашборд Grafana для ЛР 4: lab4/monitoring/grafana/dashboards/lab4.json.

Учтены комментарии преподавателя:
  * ось времени — обычные timestamp'ы Grafana (а не «минуты от старта»);
  * графики разделены на секции «по времени» и «по числу пользователей»;
  * в начале — счётчики общего вида (всего / успешно / отказы / внештатные операции ...);
  * перцентили по операциям — одна столбчатая диаграмма p50/p75/p90/p95/p99, логарифмическая шкала;
  * перцентили по времени — логарифмическая шкала;
  * доля успеха/отказов — столбчатая диаграмма со стеком 100 % (успех «перетекает» в отказ);
  * RPS — один суммарный график (без разбивки по эндпоинтам);
  * нет панелей «VU max» и «длительность итерации»;
  * CPU / память — только api и postgres, без линий лимитов;
  * всё в реальном времени (refresh 5s), прогоны различаются переменной testid,
    поэтому прогоны с разным числом пользователей видны на одних и тех же графиках.
Запуск: python3 lab4/scripts/gen_dashboard.py
"""

import itertools
import json
from pathlib import Path

DS = {"type": "prometheus", "uid": "lab4-prometheus"}
T = 'testid=~"$testid",phase!="setup"'  # все запросы прогона(ов)
TL = 'testid=~"$testid",phase!~"setup|ramp-down"'  # для графиков по числу пользователей
H = "k6_http_req_duration_seconds"
R = "k6_http_reqs_total"
C = 'container_label_lab4_testid=~"$testid",container_label_lab4_component=~"api|postgres"'
CBY = "container_label_lab4_testid, container_label_lab4_component"
CLEG = "{{container_label_lab4_component}} · {{container_label_lab4_testid}}"
QS = [("p50", 0.5), ("p75", 0.75), ("p90", 0.9), ("p95", 0.95), ("p99", 0.99)]
PCOLORS = {"p50": "#73BF69", "p75": "#FADE2A", "p90": "#FF9830", "p95": "#F2495C", "p99": "#B877D9"}
GREEN, RED = "#56A64B", "#E02F44"

panels = []
_id = 0
_y = 0


def nid():
    global _id
    _id += 1
    return _id


def target(expr, legend="", ref="A", instant=False, fmt="time_series", interval=None):
    t = {
        "datasource": DS,
        "refId": ref,
        "expr": expr,
        "legendFormat": legend or "__auto",
        "range": not instant,
        "instant": instant,
        "format": fmt,
        "editorMode": "code",
    }
    if interval:
        t["interval"] = interval
    return t


def place(w, h, x):
    return {"h": h, "w": w, "x": x, "y": _y}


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


def color_override(name, color):
    return {
        "matcher": {"id": "byName", "options": name},
        "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": color}}],
    }


def regex_color_override(regex, color):
    return {
        "matcher": {"id": "byRegexp", "options": regex},
        "properties": [{"id": "color", "value": {"mode": "fixed", "fixedColor": color}}],
    }


def stat(title, expr, x, w, unit="locale", color="blue", decimals=None, desc=""):
    fc = {
        "defaults": {
            "unit": unit,
            "color": {"mode": "fixed", "fixedColor": color},
            "thresholds": {"mode": "absolute", "steps": [{"color": color, "value": None}]},
        },
        "overrides": [],
    }
    if decimals is not None:
        fc["defaults"]["decimals"] = decimals
    panels.append(
        {
            "type": "stat",
            "id": nid(),
            "title": title,
            "description": desc,
            "datasource": DS,
            "gridPos": place(w, 4, x),
            "fieldConfig": fc,
            "options": {
                "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                "colorMode": "background_solid" if color != "text" else "value",
                "graphMode": "none",
                "justifyMode": "center",
                "textMode": "value_and_name",
                "orientation": "horizontal",
                "wideLayout": True,
                "showPercentChange": False,
            },
            "targets": [target(expr, "{{testid}}", instant=True)],
        }
    )


def timeseries(
    title,
    targets,
    x,
    w,
    h=8,
    unit="short",
    log=False,
    stack=None,
    bars=False,
    overrides=None,
    desc="",
    interval=None,
    min_=None,
    fill=10,
):
    custom = {
        "drawStyle": "bars" if bars else "line",
        "lineWidth": 1 if bars else 2,
        "fillOpacity": 100 if bars else fill,
        "showPoints": "never",
        "spanNulls": False,
        "axisSoftMin": min_ if min_ is not None else None,
        "barAlignment": 0,
        "lineInterpolation": "linear",
        "stacking": {"mode": stack or "none", "group": "A"},
    }
    if log:
        custom["scaleDistribution"] = {"type": "log", "log": 10}
    p = {
        "type": "timeseries",
        "id": nid(),
        "title": title,
        "description": desc,
        "datasource": DS,
        "gridPos": place(w, h, x),
        "fieldConfig": {
            "defaults": {"unit": unit, "custom": custom, "color": {"mode": "palette-classic"}},
            "overrides": overrides or [],
        },
        "options": {
            "legend": {"displayMode": "table", "placement": "bottom", "calcs": ["mean", "max"], "showLegend": True},
            "tooltip": {"mode": "multi", "sort": "desc"},
        },
        "targets": targets,
    }
    if interval:
        p["interval"] = interval
    panels.append(p)


def barchart(
    title,
    targets,
    transformations,
    x,
    w,
    h=9,
    unit="short",
    log=False,
    stack="none",
    overrides=None,
    desc="",
    xfield=None,
    horizontal=False,
    show_values="auto",
    rotate=0,
):
    custom = {"fillOpacity": 85, "lineWidth": 1, "gradientMode": "none", "axisSoftMin": 0}
    if log:
        custom["scaleDistribution"] = {"type": "log", "log": 10}
    opts = {
        "orientation": "horizontal" if horizontal else "vertical",
        "stacking": stack,
        "showValue": show_values,
        "groupWidth": 0.75,
        "barWidth": 0.95,
        "xTickLabelRotation": rotate,
        "legend": {"displayMode": "list", "placement": "bottom", "showLegend": True},
        "tooltip": {"mode": "multi", "sort": "none"},
    }
    if xfield:
        opts["xField"] = xfield
        # Единица оси Y не должна применяться к подписям оси X (иначе «10 s», «1000%»).
        overrides = (overrides or []) + [
            {"matcher": {"id": "byName", "options": xfield}, "properties": [{"id": "unit", "value": "string"}]}
        ]
    panels.append(
        {
            "type": "barchart",
            "id": nid(),
            "title": title,
            "description": desc,
            "datasource": DS,
            "gridPos": place(w, h, x),
            "fieldConfig": {
                "defaults": {"unit": unit, "custom": custom, "color": {"mode": "palette-classic"}},
                "overrides": overrides or [],
            },
            "options": opts,
            "targets": targets,
            "transformations": transformations,
        }
    )


def advance(h):
    global _y
    _y += h


# ------------------------------------------------------------------ 1. Счётчики общего вида
row("Итоги прогона (по каждому выбранному прогону)")
# Счётчики и гистограммы k6 накопительные с начала прогона, поэтому итог = последнее значение каждой серии
# к концу окна, а не прирост за окно: цифры не зависят от того, где начинается окно дашборда.
# Ретроспектива 1d, а не $__range: k6 делит серии по load_level/phase, и серия ранней ступени перестаёт
# обновляться задолго до конца прогона. В итог попадают только прогоны, видимые в окне (and on testid).
LB = "1d"
VISIBLE = 'group by (testid)(count_over_time(k6_vus{testid=~"$testid"}[$__range]))'


def tot(extra=""):
    return f"(sum by (testid)(last_over_time({R}{{{T}{extra}}}[{LB}])) and on (testid) {VISIBLE})"


# "or ... * 0" — чтобы при отсутствии отказов панель показывала 0, а не «No data».
def tot0(extra=""):
    return f"({tot(extra)} or {tot()} * 0)"


def HQ(q):  # PromQL helper, upper case like the other query constants
    return f"(histogram_quantile({q}, sum by (testid)(last_over_time({H}{{{T}}}[{LB}]))) and on (testid) {VISIBLE})"


RUN_S = (
    f'(max by (testid)(last_over_time(k6_lab4_run_clock_ts{{testid=~"$testid"}}[{LB}]))'
    f' - max by (testid)(last_over_time(k6_lab4_run_start_ts{{testid=~"$testid"}}[{LB}])))'
)
stat("Всего запросов", tot(), 0, 4, color="#5794F2", decimals=0)
stat("Успешно", tot0(',expected_response="true"'), 4, 4, color=GREEN, decimals=0)
stat(
    "Отказы",
    tot0(',expected_response="false"'),
    8,
    4,
    color=RED,
    decimals=0,
    desc="Неожиданные ответы: 5xx, таймауты, обрывы соединения, 4xx на корректный запрос.",
)
stat(
    "Доля отказов",
    f"{tot0(',expected_response="false"')} / {tot()}",
    12,
    3,
    unit="percentunit",
    color="#FF7383",
    decimals=2,
)
stat(
    "Внештатные операции",
    tot0(',op_kind="invalid"'),
    15,
    3,
    color="#FF9830",
    decimals=0,
    desc="Ошибочные действия пользователей (неверный пароль, битый токен, невалидные данные). "
    "Сервер обязан ответить ожидаемым 4xx — тогда это не отказ.",
)
stat(
    "Сессий пользователей",
    f"sum by (testid)(last_over_time(k6_lab4_sessions_total{{{T}}}[{LB}])) and on (testid) {VISIBLE}",
    18,
    3,
    decimals=0,
    color="#8AB8FF",
    desc="Полных циклов логин → действия → logout.",
)
# Для прогонов до появления k6_lab4_run_*_ts — запасной вариант по числу точек k6_vus (push каждые 2 с).
RUN_S_OLD = f'(sum by (testid)(count_over_time(k6_vus{{testid=~"$testid"}}[{LB}])) * 2)'
stat(
    "Средний RPS",
    f"({tot()} / {RUN_S}) or ({tot()} / {RUN_S_OLD})",
    21,
    3,
    unit="reqps",
    color="#B877D9",
    decimals=1,
    desc="Все запросы прогона / длительность прогона (от старта сценария до последней итерации).",
)
advance(4)
stat("p50 задержки", HQ(0.5), 0, 4, unit="s", color="text")
stat("p75 задержки", HQ(0.75), 4, 4, unit="s", color="text")
stat("p90 задержки", HQ(0.9), 8, 4, unit="s", color="text")
stat("p95 задержки", HQ(0.95), 12, 4, unit="s", color="text")
stat("p99 задержки", HQ(0.99), 16, 4, unit="s", color="text")
stat(
    "Пиковый RPS",
    f"max by (testid)(max_over_time(sum by (testid)(rate({R}{{{T}}}[10s]))[$__range:5s]))",
    20,
    4,
    unit="reqps",
    color="text",
    decimals=1,
    desc="Максимум RPS в видимом окне (из накопительных счётчиков пик за весь прогон не восстановить).",
)
advance(4)

# ------------------------------------------------------------------ 2. По времени
row("По времени")
timeseries(
    "Пользователи (VU)", [target('sum by (testid)(k6_vus{testid=~"$testid"})', "{{testid}}")], 0, 8, h=8, fill=20
)
timeseries(
    "Средний RPS (запросов/с, все операции)",
    [
        target(f"sum by (testid)(rate({R}{{{T}}}[$__rate_interval]))", "всего · {{testid}}", "A"),
        target(
            f'sum by (testid)(rate({R}{{{T},expected_response="true"}}[$__rate_interval]))', "успешно · {{testid}}", "B"
        ),
    ],
    8,
    16,
    h=8,
    unit="reqps",
)
advance(8)

timeseries(
    "Перцентили задержки по времени (лог.)",
    [
        target(
            f"histogram_quantile({q}, sum by (testid)(rate({H}{{{T}}}[$__rate_interval])))",
            f"{n} · {{{{testid}}}}",
            chr(65 + i),
        )
        for i, (n, q) in enumerate(QS)
    ],
    0,
    16,
    h=12,
    unit="s",
    log=True,
    overrides=[regex_color_override(f"^{n} ", c) for n, c in PCOLORS.items()],
    desc="p50 / p75 / p90 / p95 / p99 всех запросов, окно $__rate_interval. Логарифмическая шкала.",
)
timeseries(
    "Успех / отказы (доля, %)",
    [
        target(f'sum(increase({R}{{{T},expected_response="true"}}[$__interval]))', "Успех", "A"),
        target(
            f'sum(increase({R}{{{T},expected_response="false"}}[$__interval])) or sum(increase({R}{{{T}}}[$__interval])) * 0',
            "Отказ",
            "B",
        ),
    ],
    16,
    8,
    h=12,
    unit="short",
    stack="percent",
    bars=True,
    interval="15s",
    overrides=[color_override("Успех", GREEN), color_override("Отказ", RED)],
    desc="Столбцы со стеком 100 %: зелёная часть — успешные ответы, красная — отказы.",
)
advance(12)

panels.append(
    {
        "type": "heatmap",
        "id": nid(),
        "title": "Распределение задержек во времени (тепловая карта)",
        "datasource": DS,
        "gridPos": place(16, 9, 0),
        "interval": "10s",
        "options": {
            "calculate": False,
            "cellGap": 0,
            "color": {
                "mode": "scheme",
                "scheme": "Spectral",
                "reverse": True,
                "scale": "exponential",
                "exponent": 0.5,
                "steps": 64,
            },
            "yAxis": {"unit": "s", "axisPlacement": "left"},
            "rowsFrame": {"layout": "auto"},
            "tooltip": {"mode": "single", "yHistogram": True, "showColorScale": True},
            "legend": {"show": True},
            "filterValues": {"le": 1e-9},
        },
        "fieldConfig": {"defaults": {}, "overrides": []},
        "targets": [target(f"sum(increase({H}{{{T}}}[$__interval]))", "", "A", fmt="heatmap")],
    }
)
timeseries(
    "Отказы по кодам ответа (запросов/с)",
    [
        target(f'sum by (status)(rate({R}{{{T},expected_response="false"}}[$__rate_interval]))', "HTTP {{status}}"),
    ],
    16,
    8,
    h=9,
    unit="reqps",
    desc="status=0 — таймаут или обрыв соединения.",
)
advance(9)

timeseries(
    "ЦП (% одного ядра) — api / postgres",
    [
        target(f"sum by ({CBY})(rate(container_cpu_usage_seconds_total{{{C}}}[$__rate_interval])) * 100", CLEG),
    ],
    0,
    12,
    h=8,
    unit="percent",
    overrides=[regex_color_override("^api", "#5794F2"), regex_color_override("^postgres", "#FF9830")],
)
timeseries(
    "Память (МБ) — api / postgres",
    [
        target(f"sum by ({CBY})(container_memory_working_set_bytes{{{C}}}) / 1048576", CLEG),
    ],
    12,
    12,
    h=8,
    unit="decmbytes",
    overrides=[regex_color_override("^api", "#5794F2"), regex_color_override("^postgres", "#FF9830")],
)
advance(8)
timeseries(
    "Диск: чтение / запись (байт/с)",
    [
        target(
            f"sum by ({CBY})(rate(container_fs_writes_bytes_total{{{C}}}[$__rate_interval]))", "запись · " + CLEG, "A"
        ),
        target(
            f"sum by ({CBY})(rate(container_fs_reads_bytes_total{{{C}}}[$__rate_interval]))", "чтение · " + CLEG, "B"
        ),
    ],
    0,
    12,
    h=8,
    unit="Bps",
)
timeseries(
    "Сеть: приём / передача (байт/с)",
    [
        target(
            f"sum by ({CBY})(rate(container_network_receive_bytes_total{{{C}}}[$__rate_interval]))",
            "приём · " + CLEG,
            "A",
        ),
        target(
            f"sum by ({CBY})(rate(container_network_transmit_bytes_total{{{C}}}[$__rate_interval]))",
            "передача · " + CLEG,
            "B",
        ),
    ],
    12,
    12,
    h=8,
    unit="Bps",
)
advance(8)

# ------------------------------------------------------------------ 3. По числу пользователей
row("По числу пользователей (load_level — число VU по профилю нагрузки)")
LEVEL_SORT = [
    {
        "id": "convertFieldType",
        "options": {"conversions": [{"targetField": "load_level", "destinationType": "number"}]},
    },
    {"id": "sortBy", "options": {"sort": [{"field": "load_level", "desc": False}]}},
    {
        "id": "convertFieldType",
        "options": {"conversions": [{"targetField": "load_level", "destinationType": "string"}]},
    },
]


def merged(renames, exclude=("Time",)):
    return [
        {"id": "merge", "options": {}},
        {"id": "organize", "options": {"excludeByName": dict.fromkeys(exclude, True), "renameByName": renames}},
    ]


barchart(
    "Перцентили задержки по числу пользователей (лог.)",
    [
        target(
            f"histogram_quantile({q}, sum by (load_level)(increase({H}{{{TL}}}[$__range])))",
            "",
            chr(65 + i),
            True,
            "table",
        )
        for i, (n, q) in enumerate(QS)
    ],
    merged({f"Value #{chr(65 + i)}": n for i, (n, _) in enumerate(QS)}) + LEVEL_SORT,
    0,
    12,
    unit="s",
    log=True,
    xfield="load_level",
    overrides=[color_override(n, c) for n, c in PCOLORS.items()],
    show_values="never",
)
barchart(
    "Средний RPS по числу пользователей",
    [
        target(
            f"avg_over_time((sum by (load_level)(rate({R}{{{TL}}}[30s])) > 0)[$__range:10s])", "", "A", True, "table"
        ),
        target(
            f'avg_over_time((sum by (load_level)(rate({R}{{{TL},expected_response="true"}}[30s])) > 0)[$__range:10s])',
            "",
            "B",
            True,
            "table",
        ),
    ],
    merged({"Value #A": "всего", "Value #B": "успешно"}) + LEVEL_SORT,
    12,
    12,
    unit="reqps",
    xfield="load_level",
    overrides=[color_override("всего", "#5794F2"), color_override("успешно", GREEN)],
    desc="Среднее значение RPS за время, пока профиль нагрузки находился на данном уровне.",
)
advance(9)
LVL_ALL = f"sum by (load_level)(increase({R}{{{TL}}}[$__range]))"
barchart(
    "Успех / отказы по числу пользователей (доля, %)",
    [
        target(
            f'(sum by (load_level)(increase({R}{{{TL},expected_response="true"}}[$__range])) or {LVL_ALL} * 0) / {LVL_ALL}',
            "",
            "A",
            True,
            "table",
        ),
        target(
            f'(sum by (load_level)(increase({R}{{{TL},expected_response="false"}}[$__range])) or {LVL_ALL} * 0) / {LVL_ALL}',
            "",
            "B",
            True,
            "table",
        ),
    ],
    merged({"Value #A": "Успех", "Value #B": "Отказ"}) + LEVEL_SORT,
    0,
    12,
    unit="percentunit",
    stack="normal",
    xfield="load_level",
    overrides=[color_override("Успех", GREEN), color_override("Отказ", RED)],
    show_values="never",
    desc="Столбцы со стеком до 100 %: зелёная часть — успешные ответы, красная — отказы.",
)
panels[-1]["fieldConfig"]["defaults"].update({"min": 0, "max": 1})
barchart(
    "Отказы по числу пользователей (шт.)",
    [
        target(
            f'sum by (load_level)(increase({R}{{{TL},expected_response="false"}}[$__range])) or sum by (load_level)(increase({R}{{{TL}}}[$__range])) * 0',
            "",
            "A",
            True,
            "table",
        ),
    ],
    merged({"Value #A": "отказы", "Value": "отказы"}) + LEVEL_SORT,
    12,
    12,
    xfield="load_level",
    overrides=[color_override("отказы", RED)],
)
advance(9)

# ------------------------------------------------------------------ 4. Распределение задержек
row("Распределение задержек")
barchart(
    "Перцентили по операциям (лог.): p50 / p75 / p90 / p95 / p99",
    [
        target(
            f"histogram_quantile({q}, sum by (name)(increase({H}{{{T}}}[$__range])))", "", chr(65 + i), True, "table"
        )
        for i, (n, q) in enumerate(QS)
    ],
    merged({f"Value #{chr(65 + i)}": n for i, (n, _) in enumerate(QS)})
    + [
        {"id": "sortBy", "options": {"sort": [{"field": "p95", "desc": True}]}},
    ],
    0,
    24,
    h=10,
    unit="s",
    log=True,
    xfield="name",
    overrides=[color_override(n, c) for n, c in PCOLORS.items()],
    show_values="never",
)
advance(10)

BUCKETS = [0, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, None]
HR = f"sum(increase({H}{{{T}}}[$__range]))"


def fmt_ms(s):
    return "∞" if s is None else (f"{s * 1000:g} мс" if s < 1 else f"{s:g} с")


hist_targets = []
for i, (lo, hi) in enumerate(itertools.pairwise(BUCKETS)):
    hi_q = "+Inf" if hi is None else hi
    hist_targets.append(
        target(
            f"histogram_fraction({lo}, {hi_q}, {HR}) * histogram_count({HR})",
            f"{fmt_ms(lo) if lo else '0'} – {fmt_ms(hi)}",
            f"H{i:02d}",
            True,
        )
    )
barchart(
    "Гистограмма распределения задержек (число запросов)",
    hist_targets,
    [
        {"id": "reduce", "options": {"mode": "seriesToRows", "reducers": ["lastNotNull"], "includeTimeField": False}},
        {"id": "organize", "options": {"renameByName": {"Field": "интервал", "Last *": "запросов"}}},
    ],
    0,
    14,
    h=10,
    unit="short",
    xfield="интервал",
    rotate=-35,
    overrides=[color_override("запросов", "#5794F2")],
)
barchart(
    "Перцентили по числу запросов (все операции, лог.)",
    [target(f"histogram_quantile({q}, {HR})", n, chr(65 + i), True) for i, (n, q) in enumerate(QS)],
    [
        {"id": "reduce", "options": {"mode": "seriesToRows", "reducers": ["lastNotNull"], "includeTimeField": False}},
        {"id": "organize", "options": {"renameByName": {"Field": "перцентиль", "Last *": "задержка"}}},
    ],
    14,
    10,
    h=10,
    unit="s",
    log=True,
    xfield="перцентиль",
    overrides=[color_override("задержка", "#B877D9")],
    desc="Доля запросов (50 / 75 / 90 / 95 / 99 %), выполненных не дольше указанного времени.",
)
advance(9)

# ------------------------------------------------------------------ 5. Мобильное приложение (полный флоу, APP=1)
# Серии из Pushgateway накопительные в пределах прогона, поэтому итог за интервал = max_over_time
# (increase() теряет первые значения каждой серии).
row("Мобильное приложение — полный флоу через UI (прогоны с APP=1)")
A = 'testid=~"$testid"'
SB = "lab4_app_step_duration_seconds_bucket"
HB = "lab4_app_http_duration_seconds_bucket"
STEP_FILTER = 'ok="true",step!~"session|session_error"'


def sess(ok):
    return (
        f'(sum by (testid)(last_over_time(lab4_app_steps_total{{{A},step="session",ok="{ok}"}}[{LB}]))'
        f" and on (testid) {VISIBLE})"
    )


stat(
    "Сессий в приложении: успешно",
    sess("true"),
    0,
    4,
    color=GREEN,
    decimals=0,
    desc="Полных сессий через UI: открыть → войти → тема → вопрос → синхронизация → выйти.",
)
stat("Сессий: с ошибкой", f"{sess('false')} or ({sess('true')} * 0)", 4, 4, color=RED, decimals=0)
stat(
    "Холодный старт p50",
    f"histogram_quantile(0.5, sum by (testid, le)(last_over_time(lab4_app_cold_start_seconds_bucket{{{A}}}[{LB}]))) and on (testid) {VISIBLE}",
    8,
    4,
    unit="s",
    color="text",
)
stat(
    "Вход в приложении p95",
    f'histogram_quantile(0.95, sum by (testid, le)(last_over_time({SB}{{{A},step="login",ok="true"}}[{LB}]))) and on (testid) {VISIBLE}',
    12,
    4,
    unit="s",
    color="text",
    desc="От нажатия «Войти» до экрана тем (вход + синхронизация аккаунта).",
)
stat(
    "Синхронизация p95",
    f'histogram_quantile(0.95, sum by (testid, le)(last_over_time({SB}{{{A},step="sync_confirmed",ok="true"}}[{LB}]))) and on (testid) {VISIBLE}',
    16,
    4,
    unit="s",
    color="text",
    desc="От сохранения вопроса до подтверждения сервером (очередь синхронизации пуста).",
)
stat(
    "Память приложения (PSS) max",
    f"max by (testid)(max_over_time(lab4_app_memory_pss_mib{{{A}}}[$__range]))",
    20,
    4,
    unit="decmbytes",
    color="text",
    decimals=0,
)
advance(4)

timeseries(
    "Шаги UI: p95 по времени (лог.)",
    [
        target(f"histogram_quantile(0.95, sum by (step, le)(rate({SB}{{{A},{STEP_FILTER}}}[1m])))", "{{step}}"),
    ],
    0,
    12,
    h=10,
    unit="s",
    log=True,
    desc="Время шага с точки зрения пользователя: от действия до результата на экране. Окно 1 мин.",
)
timeseries(
    "Шаги UI: успех / ошибка (доля, %)",
    [
        target(
            f'sum(increase(lab4_app_steps_total{{{A},ok="true",step!~"session|session_error"}}[$__interval]))',
            "Успех",
            "A",
        ),
        target(
            f'sum(increase(lab4_app_steps_total{{{A},ok="false",step!~"session|session_error"}}[$__interval])) or '
            f'sum(increase(lab4_app_steps_total{{{A},step!~"session|session_error"}}[$__interval])) * 0',
            "Ошибка",
            "B",
        ),
    ],
    12,
    12,
    h=10,
    stack="percent",
    bars=True,
    interval="30s",
    overrides=[color_override("Успех", GREEN), color_override("Ошибка", RED)],
)
advance(10)

timeseries(
    "ЦП приложения и эмулятора (%)",
    [
        target(f"max by (testid)(lab4_app_cpu_percent{{{A}}})", "процесс приложения (% ядра) · {{testid}}", "A"),
        target(f"max by (testid)(lab4_app_device_cpu_percent{{{A}}})", "весь эмулятор (% всех ядер) · {{testid}}", "B"),
    ],
    0,
    12,
    h=8,
    unit="percent",
)
timeseries(
    "Память приложения (МБ)",
    [
        target(f"max by (testid)(lab4_app_memory_pss_mib{{{A}}})", "PSS · {{testid}}", "A"),
        target(f"max by (testid)(lab4_app_memory_rss_mib{{{A}}})", "RSS · {{testid}}", "B"),
        target(f"max by (testid)(lab4_app_memory_java_heap_mib{{{A}}})", "Java heap · {{testid}}", "C"),
        target(f"max by (testid)(lab4_app_memory_native_heap_mib{{{A}}})", "Native heap · {{testid}}", "D"),
    ],
    12,
    12,
    h=8,
    unit="decmbytes",
)
advance(8)

barchart(
    "Перцентили шагов UI (лог.): p50 / p75 / p90 / p95 / p99",
    [
        target(
            f'histogram_quantile({q}, sum by (step, le)(max_over_time({SB}{{{A},ok="true",step!="session_error"}}[$__range])))',
            "",
            chr(65 + i),
            True,
            "table",
        )
        for i, (n, q) in enumerate(QS)
    ],
    merged({f"Value #{chr(65 + i)}": n for i, (n, _) in enumerate(QS)})
    + [
        {"id": "sortBy", "options": {"sort": [{"field": "p95", "desc": True}]}},
    ],
    0,
    12,
    h=10,
    unit="s",
    log=True,
    xfield="step",
    overrides=[color_override(n, c) for n, c in PCOLORS.items()],
    show_values="never",
)
barchart(
    "Шаги UI по числу пользователей на сервере: p95 (лог.)",
    [
        target(
            f'histogram_quantile(0.95, sum by (load_level, step, le)(max_over_time({SB}{{{A},{STEP_FILTER},load_level!="0"}}[$__range])))',
            "",
            "A",
            True,
            "table",
        ),
    ],
    [
        {"id": "groupingToMatrix", "options": {"columnField": "step", "rowField": "load_level", "valueField": "Value"}},
        {"id": "renameByRegex", "options": {"regex": "load_level\\\\step", "renamePattern": "load_level"}},
    ]
    + LEVEL_SORT,
    12,
    12,
    h=10,
    unit="s",
    log=True,
    xfield="load_level",
    show_values="never",
    desc="Как нагрузка k6 на сервер (load_level, VU) отражается на времени действий реального пользователя в приложении.",
)
advance(10)

barchart(
    "HTTP на стороне приложения: перцентили по запросам (лог.)",
    [
        target(
            f'histogram_quantile({q}, sum by (path, le)(max_over_time({HB}{{{A},status=~"2xx|3xx|4xx"}}[$__range])))',
            "",
            chr(65 + i),
            True,
            "table",
        )
        for i, (n, q) in enumerate(QS)
    ],
    merged({f"Value #{chr(65 + i)}": n for i, (n, _) in enumerate(QS)})
    + [
        {"id": "sortBy", "options": {"sort": [{"field": "p95", "desc": True}]}},
    ],
    0,
    16,
    h=10,
    unit="s",
    log=True,
    xfield="path",
    overrides=[color_override(n, c) for n, c in PCOLORS.items()],
    show_values="never",
    rotate=-25,
    desc="Время HTTP-запросов, измеренное OkHttp в приложении (включает сеть эмулятора).",
)
barchart(
    "Холодный старт приложения",
    [
        target(
            f"histogram_quantile({q}, sum by (le)(max_over_time(lab4_app_cold_start_seconds_bucket{{{A}}}[$__range])))",
            n,
            chr(65 + i),
            True,
        )
        for i, (n, q) in enumerate(QS)
    ],
    [
        {"id": "reduce", "options": {"mode": "seriesToRows", "reducers": ["lastNotNull"], "includeTimeField": False}},
        {"id": "organize", "options": {"renameByName": {"Field": "перцентиль", "Last *": "время"}}},
    ],
    16,
    8,
    h=10,
    unit="s",
    xfield="перцентиль",
    overrides=[color_override("время", "#8AB8FF")],
    desc="am start -W (TotalTime), выполняется в начале прогона.",
)
advance(10)


dashboard = {
    "uid": "lab4-studymate",
    "title": "ЛР 4 — нагрузочное тестирование StudyMate",
    "tags": ["lab4", "k6", "load-testing"],
    "timezone": "browser",
    "editable": True,
    "graphTooltip": 1,
    "refresh": "5s",
    "schemaVersion": 41,
    "version": 1,
    "time": {"from": "now-30m", "to": "now"},
    "timepicker": {"refresh_intervals": ["5s", "10s", "30s", "1m", "5m"]},
    "templating": {
        "list": [
            {
                "name": "testid",
                "label": "Прогон (testid)",
                "type": "query",
                "datasource": DS,
                "query": {"query": "label_values(k6_vus, testid)", "refId": "testid"},
                "definition": "label_values(k6_vus, testid)",
                "refresh": 2,
                "multi": True,
                "includeAll": True,
                "allValue": ".+",
                "sort": 2,
                "current": {"selected": True, "text": ["All"], "value": ["$__all"]},
            }
        ]
    },
    "annotations": {
        "list": [
            {
                "builtIn": 1,
                "datasource": {"type": "grafana", "uid": "-- Grafana --"},
                "enable": True,
                "hide": True,
                "name": "Annotations & Alerts",
                "type": "dashboard",
            }
        ]
    },
    "panels": panels,
}

out = Path(__file__).resolve().parents[1] / "monitoring/grafana/dashboards/lab4.json"
out.write_text(json.dumps(dashboard, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print(f"written {out} ({len(panels)} panels)")
