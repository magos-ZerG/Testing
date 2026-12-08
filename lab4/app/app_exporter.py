#!/usr/bin/env python3
"""ЛР 4 — экспортер метрик мобильного приложения (полный флоу) в Prometheus через Pushgateway.

Работает на хосте рядом с adb. Источники:
  * adb logcat, тег LAB4    — время шагов UI из инструментального теста Lab4FullFlowLoadTest;
  * adb logcat, тег Network — время каждого HTTP-запроса на стороне клиента (NetworkLoggingInterceptor);
  * /proc/<pid>/stat|status, dumpsys meminfo — CPU и память процесса приложения;
  * am start -W             — холодный старт приложения (--cold-starts N в начале прогона).
Каждое наблюдение помечается load_level — текущим уровнем нагрузки k6 (из Prometheus), чтобы
строить графики приложения «по числу пользователей». Сырые события пишутся в JSONL для report.py.
Только стандартная библиотека.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from collections import defaultdict
from typing import NamedTuple

STEP_BUCKETS = [0.05, 0.1, 0.25, 0.5, 0.75, 1, 1.5, 2, 3, 5, 7.5, 10, 15, 20, 30, 45, 60, 90, 120]
HTTP_BUCKETS = [0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 30]
START_BUCKETS = [0.1, 0.2, 0.3, 0.5, 0.75, 1, 1.5, 2, 3, 5, 10]

RE_STEP = re.compile(r"metric step=(\S+) ms=(\d+) ok=(true|false)(?:.*error=(\S+))?")
RE_HTTP = re.compile(r"HTTP response received: method=(\S+) path=(\S+) status=(\d+) durationMs=(\d+)")
RE_HTTP_FAIL = re.compile(r"HTTP request failed: method=(\S+) path=(\S+)")
RE_ID = re.compile(r"/[0-9a-fA-F-]{8,}(?=/|$)")


class Histogram:
    def __init__(self, name: str, help_: str, buckets: list[float]):
        self.name, self.help, self.buckets = name, help_, buckets
        self.series: dict[tuple, list] = {}  # labels -> [bucket_counts..., sum, count]

    def observe(self, labels: dict, value: float) -> None:
        key = tuple(sorted(labels.items()))
        s = self.series.setdefault(key, [0] * len(self.buckets) + [0.0, 0])
        for i, b in enumerate(self.buckets):
            if value <= b:
                s[i] += 1
        s[-2] += value
        s[-1] += 1

    def render(self) -> list[str]:
        out = [f"# HELP {self.name} {self.help}", f"# TYPE {self.name} histogram"]
        for key, s in self.series.items():
            base = ",".join(f'{k}="{v}"' for k, v in key)
            sep = "," if base else ""
            for i, b in enumerate(self.buckets):
                out.append(f'{self.name}_bucket{{{base}{sep}le="{b}"}} {s[i]}')
            out.append(f'{self.name}_bucket{{{base}{sep}le="+Inf"}} {s[-1]}')
            out.append(f"{self.name}_sum{{{base}}} {s[-2]}")
            out.append(f"{self.name}_count{{{base}}} {s[-1]}")
        return out


class Gauges:
    def __init__(self):
        self.values: dict[str, tuple[str, float]] = {}

    def set(self, name: str, help_: str, value: float) -> None:
        self.values[name] = (help_, value)

    def render(self) -> list[str]:
        out = []
        for name, (help_, v) in self.values.items():
            out += [f"# HELP {name} {help_}", f"# TYPE {name} gauge", f"{name} {v}"]
        return out


class ProcSample(NamedTuple):
    """One reading of the app process (/proc/<pid>) and of the whole device (/proc/stat)."""

    ticks: int | None  # utime + stime of the process, clock ticks
    at: float  # monotonic time of the reading
    rss_mib: float
    threads: int
    dev: list[int]  # aggregate "cpu" line of /proc/stat


def _status_value(lines: list[str], key: str) -> int:
    return next((int(x.split()[1]) for x in lines if x.startswith(key)), 0)


def parse_proc_sample(raw: str, now: float) -> ProcSample:
    lines = raw.splitlines()
    st = lines[0].rsplit(")", 1)[1].split()
    return ProcSample(
        ticks=int(st[11]) + int(st[12]),  # utime + stime (поля 14, 15)
        at=now,
        rss_mib=_status_value(lines, "VmRSS") / 1024,
        threads=_status_value(lines, "Threads"),
        dev=[int(x) for x in next(x for x in lines if x.startswith("cpu ")).split()[1:]],
    )


def process_cpu_percent(prev: ProcSample | None, cur: ProcSample) -> float | None:
    """CPU of the process in % of one core between two readings (100 ticks per second)."""
    if prev is None or prev.ticks is None or cur.ticks is None or prev.ticks > cur.ticks:
        return None
    return (cur.ticks - prev.ticks) / 100 / (cur.at - prev.at) * 100


def device_cpu_percent(prev: ProcSample | None, cur: ProcSample) -> float | None:
    """Device-wide CPU load: everything except idle (field 4) and iowait (field 5)."""
    if prev is None:
        return None
    busy = (sum(cur.dev) - cur.dev[3] - cur.dev[4]) - (sum(prev.dev) - prev.dev[3] - prev.dev[4])
    total = sum(cur.dev) - sum(prev.dev)
    return busy / total * 100 if total > 0 else None


class Exporter:
    def __init__(self, a):
        self.a = a
        self.lock = threading.Lock()
        self.step_h = Histogram(
            "lab4_app_step_duration_seconds", "Время шага пользовательского флоу в UI приложения", STEP_BUCKETS
        )
        self.http_h = Histogram(
            "lab4_app_http_duration_seconds", "Время HTTP-запроса на стороне приложения (OkHttp)", HTTP_BUCKETS
        )
        self.start_h = Histogram(
            "lab4_app_cold_start_seconds", "Холодный старт приложения (am start -W TotalTime)", START_BUCKETS
        )
        self.counters: dict[tuple, float] = defaultdict(float)
        self.gauges = Gauges()
        self.load_level = "0"
        # Opened for the exporter's whole lifetime, closed in main() on shutdown.
        self.events = open(a.events, "a", encoding="utf-8") if a.events else None  # noqa: SIM115
        self.stop = threading.Event()

    # ------------------------------------------------------------------ helpers
    def adb(self, *cmd: str, timeout: float = 15) -> str:
        r = subprocess.run(["adb", "-s", self.a.serial, *cmd], capture_output=True, text=True, timeout=timeout)
        return r.stdout

    def event(self, kind: str, **fields) -> None:
        events = self.events  # may be detached and closed by main() during shutdown
        if events:
            fields.update(kind=kind, ts=round(time.time(), 3), load_level=self.load_level)
            with contextlib.suppress(ValueError):  # "I/O operation on closed file" while stopping
                events.write(json.dumps(fields, ensure_ascii=False) + "\n")
                events.flush()

    def inc(self, name: str, labels: dict, v: float = 1) -> None:
        self.counters[(name, tuple(sorted(labels.items())))] += v

    # ------------------------------------------------------------------ logcat
    def logcat_loop(self) -> None:
        self.adb("logcat", "-c")
        proc = subprocess.Popen(
            ["adb", "-s", self.a.serial, "logcat", "-v", "raw", "-v", "tag", "LAB4:I", "Network:V", "*:S"],
            stdout=subprocess.PIPE,
            text=True,
            errors="replace",
        )
        assert proc.stdout
        for line in proc.stdout:
            if self.stop.is_set():
                break
            self.handle_line(line.strip())
        proc.kill()

    def handle_line(self, line: str) -> None:
        if m := RE_STEP.search(line):
            step, ms, ok, err = m.group(1), int(m.group(2)), m.group(3), m.group(4) or ""
            with self.lock:
                if ms > 0:
                    self.step_h.observe({"step": step, "ok": ok, "load_level": self.load_level}, ms / 1000)
                self.inc("lab4_app_steps_total", {"step": step, "ok": ok, "load_level": self.load_level})
            self.event("step", step=step, ms=ms, ok=ok == "true", error=err)
        elif m := RE_HTTP.search(line):
            method, path, status, ms = m.group(1), RE_ID.sub("/{id}", m.group(2)), m.group(3), int(m.group(4))
            sc = f"{status[0]}xx"
            with self.lock:
                self.http_h.observe(
                    {"method": method, "path": path, "status": sc, "load_level": self.load_level}, ms / 1000
                )
                self.inc(
                    "lab4_app_http_requests_total",
                    {"method": method, "path": path, "status": sc, "load_level": self.load_level},
                )
            self.event("http", method=method, path=path, status=int(status), ms=ms)
        elif m := RE_HTTP_FAIL.search(line):
            method, path = m.group(1), RE_ID.sub("/{id}", m.group(2))
            with self.lock:
                self.inc(
                    "lab4_app_http_requests_total",
                    {"method": method, "path": path, "status": "error", "load_level": self.load_level},
                )
            self.event("http", method=method, path=path, status=0, ms=None)

    # ------------------------------------------------------------------ ресурсы процесса
    def resources_loop(self) -> None:
        prev: ProcSample | None = None
        last_meminfo = 0.0
        while not self.stop.is_set():
            try:
                pid = self.adb("shell", "pidof", self.a.package, timeout=5).strip().split(" ")[0]
                if pid:
                    prev = self.sample_process(pid, prev)
                    if time.monotonic() - last_meminfo > 10:
                        last_meminfo = time.monotonic()
                        self.meminfo()
                else:
                    with self.lock:
                        self.gauges.set("lab4_app_up", "Процесс приложения запущен", 0)
                    # CPU of a restarted process must not be computed against the old one;
                    # the device-wide counters stay valid.
                    prev = prev._replace(ticks=None) if prev else None
            except Exception as e:  # noqa: BLE001 — экспортер не должен падать из-за одного сбоя adb
                print(f"resources: {e}", file=sys.stderr)
            self.stop.wait(2)

    def sample_process(self, pid: str, prev: ProcSample | None) -> ProcSample:
        raw = self.adb(
            "shell", f"cat /proc/{pid}/stat; grep -E 'VmRSS|Threads' /proc/{pid}/status; head -1 /proc/stat", timeout=5
        )
        cur = parse_proc_sample(raw, time.monotonic())
        with self.lock:
            cpu = process_cpu_percent(prev, cur)
            if cpu is not None:
                self.gauges.set("lab4_app_cpu_percent", "CPU процесса приложения, % одного ядра", round(cpu, 2))
                self.event("res", cpu_pct=round(cpu, 2), rss_mib=round(cur.rss_mib, 1))
            device = device_cpu_percent(prev, cur)
            if device is not None:
                self.gauges.set("lab4_app_device_cpu_percent", "Загрузка CPU всего эмулятора, %", round(device, 2))
            self.gauges.set("lab4_app_memory_rss_mib", "RSS процесса приложения, МБ", round(cur.rss_mib, 1))
            self.gauges.set("lab4_app_threads", "Потоков в процессе приложения", cur.threads)
            self.gauges.set("lab4_app_up", "Процесс приложения запущен", 1)
        return cur

    def meminfo(self) -> None:
        out = self.adb("shell", "dumpsys", "meminfo", self.a.package, timeout=10)
        vals = {}
        for key, pat in (
            ("pss", r"TOTAL PSS:\s+(\d+)"),
            ("java", r"Java Heap:\s+(\d+)"),
            ("native", r"Native Heap:\s+(\d+)"),
        ):
            if m := re.search(pat, out):
                vals[key] = int(m.group(1)) / 1024
        if not vals.get("pss") and (m := re.search(r"TOTAL\s+(\d+)", out)):
            vals["pss"] = int(m.group(1)) / 1024
        with self.lock:
            if "pss" in vals:
                self.gauges.set("lab4_app_memory_pss_mib", "PSS процесса приложения, МБ", round(vals["pss"], 1))
            if "java" in vals:
                self.gauges.set("lab4_app_memory_java_heap_mib", "Java heap приложения, МБ", round(vals["java"], 1))
            if "native" in vals:
                self.gauges.set(
                    "lab4_app_memory_native_heap_mib", "Native heap приложения, МБ", round(vals["native"], 1)
                )
        self.event("mem", **{f"{k}_mib": round(v, 1) for k, v in vals.items()})

    # ------------------------------------------------------------------ уровень нагрузки k6
    def load_level_loop(self) -> None:
        q = (
            f'topk(1, sum by (load_level)(rate(k6_http_reqs_total{{testid="{self.a.testid}",'
            f'phase!~"setup|ramp-down"}}[10s])))'
        )
        while not self.stop.is_set():
            try:
                url = f"{self.a.prometheus}/api/v1/query?{urllib.parse.urlencode({'query': q})}"
                with urllib.request.urlopen(url, timeout=5) as r:
                    res = json.load(r)["data"]["result"]
                lvl = res[0]["metric"].get("load_level", "0") if res and float(res[0]["value"][1]) > 0 else "0"
                with self.lock:
                    self.load_level = lvl
                    self.gauges.set("lab4_app_load_level", "Текущий уровень нагрузки k6 (VU)", float(lvl))
            except Exception as e:  # noqa: BLE001
                print(f"load_level: {e}", file=sys.stderr)
            self.stop.wait(2)

    # ------------------------------------------------------------------ push
    def render(self) -> str:
        with self.lock:
            lines = self.step_h.render() + self.http_h.render() + self.start_h.render() + self.gauges.render()
            seen = set()
            for (name, key), v in self.counters.items():
                if name not in seen:
                    lines.append(f"# TYPE {name} counter")
                    seen.add(name)
                labels = ",".join(f'{k}="{val}"' for k, val in key)
                lines.append(f"{name}{{{labels}}} {v}")
        return "\n".join(lines) + "\n"

    def push(self) -> None:
        url = f"{self.a.pushgateway}/metrics/job/lab4_app/testid/{urllib.parse.quote(self.a.testid, safe='')}"
        req = urllib.request.Request(
            url, data=self.render().encode(), method="PUT", headers={"Content-Type": "text/plain; version=0.0.4"}
        )
        urllib.request.urlopen(req, timeout=5).read()

    def push_loop(self) -> None:
        while not self.stop.is_set():
            try:
                self.push()
            except Exception as e:  # noqa: BLE001
                print(f"push: {e}", file=sys.stderr)
            self.stop.wait(2)

    # ------------------------------------------------------------------ холодный старт
    def cold_starts(self, n: int) -> None:
        activity = f"{self.a.package}/.MainActivity"
        for i in range(n):
            self.adb("shell", "am", "force-stop", self.a.package)
            time.sleep(1.5)
            out = self.adb("shell", "am", "start", "-W", "-n", activity, timeout=60)
            if m := re.search(r"TotalTime:\s+(\d+)", out):
                ms = int(m.group(1))
                with self.lock:
                    self.start_h.observe({"load_level": self.load_level}, ms / 1000)
                self.event("cold_start", ms=ms, n=i + 1)
                print(f"cold start {i + 1}/{n}: {ms} ms")
            time.sleep(2)
        self.adb("shell", "am", "force-stop", self.a.package)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--testid", required=True)
    ap.add_argument("--serial", default="emulator-5554")
    ap.add_argument("--package", default="com.z23u184.studymate.app")
    ap.add_argument("--pushgateway", default="http://127.0.0.1:9091")
    ap.add_argument("--prometheus", default="http://127.0.0.1:9090")
    ap.add_argument("--events", help="JSONL с сырыми событиями")
    ap.add_argument("--cold-starts", type=int, default=0)
    ap.add_argument("--ready-file", help="создать файл, когда холодные старты завершены")
    a = ap.parse_args()

    # Фоновые процессы неинтерактивного bash игнорируют SIGINT, поэтому останавливаемся по SIGTERM
    # (и по SIGINT при ручном запуске) — с финальной отправкой метрик.
    def _graceful(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, _graceful)
    signal.signal(signal.SIGINT, _graceful)

    ex = Exporter(a)
    for target in (ex.logcat_loop, ex.resources_loop, ex.load_level_loop, ex.push_loop):
        threading.Thread(target=target, daemon=True).start()
    if a.cold_starts:
        ex.cold_starts(a.cold_starts)
    if a.ready_file:
        open(a.ready_file, "w").close()
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        ex.stop.set()
        with contextlib.suppress(Exception):  # final push is best effort
            ex.push()
        events, ex.events = ex.events, None
        if events:
            events.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
