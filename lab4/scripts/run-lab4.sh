#!/usr/bin/env bash
# ЛР 4 — запуск нагрузочных прогонов StudyMate.
#
#   run-lab4.sh up                 — поднять мониторинг (Prometheus + cAdvisor + Grafana)
#   run-lab4.sh ramp|stress|soak   — один прогон на свежем стенде (новые контейнеры, пустая БД)
#   run-lab4.sh report <testid> [start] [end]  — пересобрать JSON-отчёт по уже выполненному прогону
#   run-lab4.sh shot <testid>     — скриншот дашборда прогона в reports/<testid>/dashboard.png
#   run-lab4.sh list               — список прогонов, известных Prometheus
#   run-lab4.sh down               — остановить мониторинг (данные Prometheus сохраняются)
#
# Параметры сценариев передаются переменными окружения:
#   ramp:   LEVELS=10,25,50,75,100,150,200,300 STEP=90s
#   stress: BASE_VUS=30 PEAK_VUS=300 BASELINE_DURATION=1m PEAK_DURATION=90s RECOVERY_DURATION=2m
#   soak:   VUS=80 DURATION=5m ERROR_RATE=0|0.1|0.2
#   общие:  THINK_SCALE=1 LAB4_API_WORKERS=2 LAB4_CPUSET_API=0-1 LAB4_CPUSET_DB=2-3 LAB4_CPUSET_K6=4-7
#   APP=1 LAB4_ANDROID_SERIAL=<serial> — то же на физическом телефоне по USB (adb reverse)
#   APP=1   — полный флоу: одновременно с нагрузкой k6 на сервер настоящее Android-приложение
#             (эмулятор, ядра 12-15) проходит сценарий через UI; см. app/app-flow.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
MON=(docker compose -f docker-compose.monitoring.yml)
GRAFANA_PORT="${LAB4_GRAFANA_PORT:-3000}"
PROM_PORT="${LAB4_PROMETHEUS_PORT:-9090}"
PY_IMAGE="${LAB4_PY_IMAGE:-python:3.13-slim}"

log() { printf '\033[1;36m[lab4]\033[0m %s\n' "$*"; }
# shellcheck source=../app/app-flow.sh
source "$ROOT/app/app-flow.sh"

monitoring_up() {
  log "Мониторинг: Prometheus :$PROM_PORT, Grafana :$GRAFANA_PORT, cAdvisor"
  "${MON[@]}" up -d --wait
  for _ in $(seq 1 60); do
    curl -fsS "http://127.0.0.1:$PROM_PORT/-/ready" >/dev/null 2>&1 && break
    sleep 1
  done
  log "Grafana: http://127.0.0.1:$GRAFANA_PORT/d/lab4-studymate"
}

build_image() {
  # Один образ на все прогоны: одинаковая конфигурация, каждый прогон — новые контейнеры.
  LAB4_TESTID=build docker compose -p lab4_build -f docker-compose.sut.yml build migrate
}

report() {
  local testid="$1" start="${2:-}" end="${3:-}"
  mkdir -p "reports/$testid"
  docker run --rm --network lab4_monitoring \
    -v "$ROOT/scripts:/scripts:ro,z" -v "$ROOT/reports:/reports:z" \
    --cpuset-cpus "${LAB4_CPUSET_MON:-8-11}" \
    "$PY_IMAGE" python -I /scripts/report.py \
      --prometheus http://prometheus:9090 --testid "$testid" \
      ${start:+--start "$start"} ${end:+--end "$end"} \
      --out "/reports/$testid/summary.json"
}

run_scenario() {
  local scenario="$1"
  local label=""
  case "$scenario" in
    ramp)   local lv="${LEVELS:-10,25,50,75,100,150,200,300}"; label="max${lv##*,}" ;;
    stress) label="${BASE_VUS:-30}to${PEAK_VUS:-300}" ;;
    soak)   label="vus${VUS:-80}-err$(awk "BEGIN{printf \"%d\", ${ERROR_RATE:-0}*100}")" ;;
    *) echo "unknown scenario $scenario" >&2; exit 2 ;;
  esac
  if [[ "${APP:-0}" == 1 ]]; then
    label="${label}-app"
    [[ "${LAB4_ANDROID_SERIAL:-emulator-5554}" != emulator-* ]] && label="${label}-phone"
  fi
  local testid="${scenario}-${label}-$(date +%m%d-%H%M%S)"
  # Глобальные: нужны EXIT-trap'у после выхода из функции.
  project="lab4_${testid//[^a-zA-Z0-9]/_}"
  sut=(docker compose -p "$project" -f docker-compose.sut.yml)
  export LAB4_TESTID="$testid" SCENARIO="$scenario" LAB4_UID="${SUDO_UID:-$(id -u)}" LAB4_GID="${SUDO_GID:-$(id -g)}"
  # Приложение на эмуляторе ходит на 10.0.2.2:8000 = 127.0.0.1:8000 хоста.
  [[ "${APP:-0}" == 1 ]] && export LAB4_API_PORT="${LAB4_API_PORT:-8000}"
  mkdir -p "reports/$testid"

  monitoring_up
  build_image

  cleanup() {
    [[ "${APP:-0}" == 1 ]] && app_cleanup
    log "Удаляю стенд $project (контейнеры + том БД)"
    "${sut[@]}" --profile k6 down --volumes --remove-orphans >/dev/null 2>&1 || true
  }
  trap cleanup EXIT

  log "Стенд $project: PostgreSQL (cpu ${LAB4_CPUSET_DB:-2-3}) + API x${LAB4_API_WORKERS:-2} workers (cpu ${LAB4_CPUSET_API:-0-1})"
  "${sut[@]}" up -d --wait postgres api
  [[ "${APP:-0}" == 1 ]] && app_prepare

  local start end from_ms
  start="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  from_ms=$(( $(date +%s) * 1000 - 10000 ))
  log "Прогон $testid начат. Смотреть в реальном времени:"
  log "  http://127.0.0.1:$GRAFANA_PORT/d/lab4-studymate?var-testid=$testid&from=$from_ms&to=now&refresh=5s"
  local rc=0
  if [[ "${APP:-0}" == 1 ]]; then
    # Вывод k6 — в файл: при перегрузе он пишет тысячи предупреждений, перебивая ход прогона.
    "${sut[@]}" run -T --rm --no-deps k6 > "reports/$testid/k6.log" 2>&1 &
    local k6_pid=$!
    app_wait_k6 && app_start || log "WARN: k6 не стартовал — приложение не запущено"
    wait "$k6_pid" || rc=$?
    app_stop
  else
    "${sut[@]}" run --rm --no-deps k6 || rc=$?
  fi
  end="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  # Даём Prometheus дочитать последние точки cAdvisor/k6.
  sleep 5

  log "Собираю отчёт reports/$testid/summary.json"
  report "$testid" "$start" "$end" || log "WARN: отчёт не собран"
  "${sut[@]}" logs api --no-color > "reports/$testid/api.log" 2>&1 || true
  if [[ "${LAB4_SCREENSHOT:-1}" == 1 ]]; then
    log "Скриншот дашборда reports/$testid/dashboard.png"
    bash scripts/shot.sh "$testid" || log "WARN: скриншот не снят"
  fi

  local to_ms=$(( $(date +%s) * 1000 ))
  log "Готово (k6 exit=$rc). Grafana: http://127.0.0.1:$GRAFANA_PORT/d/lab4-studymate?var-testid=$testid&from=$from_ms&to=$to_ms"
  # k6 exit 99 = нарушены thresholds — это результат измерения, а не ошибка запуска.
  [[ $rc -eq 0 || $rc -eq 99 ]]
}

cmd="${1:-help}"; shift || true
case "$cmd" in
  up) monitoring_up ;;
  down) "${MON[@]}" down ;;
  ramp|stress|soak) run_scenario "$cmd" ;;
  report) [[ $# -ge 1 ]] || { echo "usage: report <testid> [start] [end]"; exit 2; }; report "$@" ;;
  shot) [[ $# -ge 1 ]] || { echo "usage: shot <testid> [from_ms to_ms]"; exit 2; }; bash scripts/shot.sh "$@" ;;
  list) curl -fsS "http://127.0.0.1:$PROM_PORT/api/v1/label/testid/values" | python3 -c 'import json,sys; print("\n".join(json.load(sys.stdin)["data"]))' ;;
  *) sed -n '2,17p' "$0" ;;
esac
