#!/usr/bin/env bash
# ЛР 6 — сценарии ЛР 4 в вариантах трассировки и логирования.
#
#   run-lab6.sh up | down                 — стек мониторинга (Prometheus, cAdvisor, Grafana, Jaeger)
#   run-lab6.sh run <scenario> <variant>  — один прогон на свежем стенде
#   run-lab6.sh matrix <scenario>         — все 4 варианта подряд для сценария
#   run-lab6.sh all                       — matrix для всех сценариев ЛР 4 (ramp, stress, soak, soak-err10, soak-err20)
#   run-lab6.sh resummary                 — пересобрать summary.json/compare по уже выполненным прогонам
#   run-lab6.sh compare                   — сводный отчёт reports/comparison.{md,html,json}
#
# scenario: ramp | stress | soak | soak-err10 | soak-err20   (soak с 10 / 20 % ошибочных операций, как в ЛР 4)
#           (параметры — как в ЛР 4: LEVELS, STEP, VUS, DURATION, ...)
# LAB6_PROFILE=quick (по умолчанию) — укороченные профили, вся матрица 12 прогонов ≈ 25 мин;
# LAB6_PROFILE=full — длительности ЛР 4 (≈ 75 мин). Явно заданные LEVELS/VUS/... важнее профиля.
# variant:  base         — трассировка выкл., логирование по умолчанию
#           trace        — трассировка вкл.,  логирование по умолчанию
#           extlog       — трассировка выкл., расширенное логирование
#           trace-extlog — трассировка вкл.,  расширенное логирование
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
export DOCKER_GID="${DOCKER_GID:-$(stat -c %g /var/run/docker.sock)}"
MON=(docker compose -f docker-compose.monitoring.yml)
GRAFANA_PORT="${LAB6_GRAFANA_PORT:-3006}"
PROM_PORT="${LAB6_PROMETHEUS_PORT:-9096}"
JAEGER_PORT="${LAB6_JAEGER_PORT:-16686}"
PY_IMAGE="${LAB6_PY_IMAGE:-python:3.13-slim}"
VARIANTS=(base trace extlog trace-extlog)

log() { printf '\033[1;35m[lab6]\033[0m %s\n' "$*"; }

# Секреты стенда генерируются на прогон (как в ЛР 5): в репозитории паролей нет.
gen() { python3 -c 'import secrets; print(secrets.token_urlsafe(40))'; }
export LAB6_DB_PASSWORD="${LAB6_DB_PASSWORD:-$(gen)}" LAB6_JWT_SECRET="${LAB6_JWT_SECRET:-$(gen)}"

case "${LAB6_PROFILE:-quick}" in
  quick)
    : "${LEVELS:=50,150}" "${STEP:=20s}"
    : "${BASE_VUS:=30}" "${PEAK_VUS:=150}" "${BASELINE_DURATION:=15s}" "${PEAK_DURATION:=25s}" "${RECOVERY_DURATION:=50s}"
    : "${VUS:=60}" "${DURATION:=45s}" ;;
  full)
    : "${LEVELS:=10,25,50,75,100,150,200,300}" "${STEP:=90s}"
    : "${BASE_VUS:=30}" "${PEAK_VUS:=300}" "${BASELINE_DURATION:=1m}" "${PEAK_DURATION:=90s}" "${RECOVERY_DURATION:=2m}"
    : "${VUS:=80}" "${DURATION:=5m}" ;;
  *) echo "LAB6_PROFILE must be quick or full" >&2; exit 2 ;;
esac
export LEVELS STEP BASE_VUS PEAK_VUS BASELINE_DURATION PEAK_DURATION RECOVERY_DURATION VUS DURATION

variant_env() {
  case "$1" in
    base)         export LAB6_TRACING=false LAB6_LOGGING=default ;;
    trace)        export LAB6_TRACING=true  LAB6_LOGGING=default ;;
    extlog)       export LAB6_TRACING=false LAB6_LOGGING=extended ;;
    trace-extlog) export LAB6_TRACING=true  LAB6_LOGGING=extended ;;
    *) echo "unknown variant $1 (base|trace|extlog|trace-extlog)" >&2; exit 2 ;;
  esac
  export LAB6_VARIANT="$1"
}

monitoring_up() {
  log "Мониторинг: Grafana :$GRAFANA_PORT, Prometheus :$PROM_PORT, Jaeger :$JAEGER_PORT"
  "${MON[@]}" up -d --wait
  for _ in $(seq 1 60); do
    curl -fsS "http://127.0.0.1:$PROM_PORT/-/ready" >/dev/null 2>&1 && break
    sleep 1
  done
  log "Grafana: http://127.0.0.1:$GRAFANA_PORT/d/lab6-telemetry   Jaeger: http://127.0.0.1:$JAEGER_PORT"
}

pyrun() {
  docker run --rm --network lab6_monitoring \
    -v "$ROOT/scripts:/scripts:ro,z" -v "$ROOT/../lab4/scripts:/lab4scripts:ro,z" -v "$ROOT/reports:/reports:z" \
    --user "${SUDO_UID:-$(id -u)}:${SUDO_GID:-$(id -g)}" --cpuset-cpus "${LAB6_CPUSET_MON:-8-11}" "$PY_IMAGE" python -I "$@"
}

run_one() {
  local scenario="$1" variant="$2"
  local k6_scenario="$scenario" error_rate=0
  case "$scenario" in
    ramp|stress|soak) ;;
    soak-err10) k6_scenario=soak; error_rate=0.1 ;;
    soak-err20) k6_scenario=soak; error_rate=0.2 ;;
    *) echo "unknown scenario $scenario (ramp|stress|soak|soak-err10|soak-err20)" >&2; exit 2 ;;
  esac
  variant_env "$variant"
  export ERROR_RATE="$error_rate"
  local testid="lab6-${scenario//-/}-${variant}-$(date +%m%d-%H%M%S)"
  project="lab6_${testid//[^a-zA-Z0-9]/_}"
  sut=(docker compose -p "$project" -f docker-compose.sut.yml)
  export LAB4_TESTID="$testid" SCENARIO="$k6_scenario" LAB4_UID="${SUDO_UID:-$(id -u)}" LAB4_GID="${SUDO_GID:-$(id -g)}"
  mkdir -p "reports/$testid"

  monitoring_up
  LAB4_TESTID=build docker compose -p lab6_build -f docker-compose.sut.yml build migrate >/dev/null

  cleanup() {
    log "Удаляю стенд $project"
    "${sut[@]}" --profile k6 down --volumes --remove-orphans >/dev/null 2>&1 || true
  }
  trap cleanup EXIT

  log "Стенд $project: вариант=$variant (TRACING_ENABLED=$LAB6_TRACING, LOG_PROFILE=$LAB6_LOGGING)"
  "${sut[@]}" up -d --wait postgres api

  local start end from_ms rc=0
  start="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  from_ms=$(( $(date +%s) * 1000 - 10000 ))
  log "Прогон $testid начат: http://127.0.0.1:$GRAFANA_PORT/d/lab6-telemetry?var-testid=$testid&from=$from_ms&to=now&refresh=5s"
  "${sut[@]}" run --rm --no-deps k6 > "reports/$testid/k6.log" 2>&1 || rc=$?
  end="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  sleep 6   # последний scrape метрик API/cAdvisor и flush спанов

  log "Отчёты: summary.json (ЛР 4) + overhead.json (ЛР 6)"
  pyrun /lab4scripts/report.py --prometheus http://prometheus:9090 --testid "$testid" \
    --start "$start" --end "$end" --scenario "$k6_scenario" --out "/reports/$testid/summary.json" >/dev/null || log "WARN: summary.json не собран"
  pyrun /scripts/overhead.py --prometheus http://prometheus:9090 --testid "$testid" --variant "$variant" \
    --tracing "$LAB6_TRACING" --logging "$LAB6_LOGGING" --start "$start" --end "$end" \
    --out "/reports/$testid/overhead.json" || log "WARN: overhead.json не собран"
  if [[ "$k6_scenario" == stress ]]; then
    pyrun /scripts/recovery.py --prometheus http://prometheus:9090 --testid "$testid" --base-vus "$BASE_VUS" \
      --start "$start" --end "$end" --out "/reports/$testid/recovery.json" >/dev/null || log "WARN: recovery.json не собран"
  fi
  "${sut[@]}" logs api --no-color 2>/dev/null | tail -n 2000 > "reports/$testid/api-tail.log" || true

  cleanup
  trap - EXIT
  log "Готово $testid (k6 exit=$rc)"
  [[ $rc -eq 0 || $rc -eq 99 ]]   # 99 = нарушены thresholds k6: это результат измерения
}

compare() {
  pyrun /scripts/compare.py --reports /reports
  log "Сводный отчёт: $ROOT/reports/comparison.html (и .md, .json)"
}

cmd="${1:-help}"; shift || true
case "$cmd" in
  up) monitoring_up ;;
  down) "${MON[@]}" down ;;
  run) [[ $# -eq 2 ]] || { echo "usage: run <scenario> <variant>"; exit 2; }; run_one "$1" "$2"; compare ;;
  matrix)
    [[ $# -eq 1 ]] || { echo "usage: matrix <scenario>"; exit 2; }
    for v in "${VARIANTS[@]}"; do run_one "$1" "$v"; sleep "${LAB6_COOLDOWN:-3}"; done
    compare ;;
  all)
    for s in ramp stress soak soak-err10 soak-err20; do
      for v in "${VARIANTS[@]}"; do run_one "$s" "$v"; sleep "${LAB6_COOLDOWN:-3}"; done
    done
    compare ;;
  compare) compare ;;
  resummary)
    # Пересчёт отчётов ЛР 4 по сохранённым в Prometheus данным (границы прогона — из overhead.json).
    for d in reports/lab6-*/; do
      t="$(basename "$d")"; tok="$(cut -d- -f2 <<<"$t")"
      case "$tok" in soakerr*) sc=soak ;; *) sc="$tok" ;; esac
      read -r st en < <(python3 -c 'import json,sys; o=json.load(open(sys.argv[1])); print(o["start"], o["end"])' "$d/overhead.json")
      pyrun /lab4scripts/report.py --prometheus http://prometheus:9090 --testid "$t" --start "$st" --end "$en" \
        --scenario "$sc" --out "/reports/$t/summary.json" >/dev/null && log "summary.json: $t"
      if [[ "$sc" == stress ]]; then
        pyrun /scripts/recovery.py --prometheus http://prometheus:9090 --testid "$t" --base-vus "$BASE_VUS" \
          --start "$st" --end "$en" --out "/reports/$t/recovery.json" >/dev/null && log "recovery.json: $t"
      fi
    done
    compare ;;
  *) sed -n '2,16p' "$0" ;;
esac
