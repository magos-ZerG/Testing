#!/usr/bin/env bash
# LR8: LR4 fixed-load (soak) test with the Telegram mock server in the test loop.
#   VUS=50 DURATION=3m MOCK_LATENCY_MS=80 bash lab8/scripts/load-lab8.sh
set -euo pipefail
LAB8="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$LAB8"
log() { printf '\033[1;32m[lab8-load]\033[0m %s\n' "$*"; }
gen() { python3 -c 'import secrets; print(secrets.token_urlsafe(40))'; }

export VUS="${VUS:-50}" DURATION="${DURATION:-3m}" MOCK_LATENCY_MS="${MOCK_LATENCY_MS:-80}"
export LAB8_DB_PASSWORD="$(gen)" LAB8_JWT_SECRET="$(gen)"
# Mock-mode token from the mock configuration (not a secret).
export LAB8_MOCK_BOT_TOKEN="$(sed -n 's/^TELEGRAM_BOT_TOKEN=//p' config/telegram.mock.env)"
export LAB4_TESTID="lab8-soak-vus${VUS}-$(date +%m%d-%H%M%S)" LAB4_UID="$(id -u)" LAB4_GID="$(id -g)"
project="lab8load_${LAB4_TESTID//[^a-zA-Z0-9]/_}"
dc=(docker compose -p "$project" -f docker-compose.load.yml)
mkdir -p "reports/$LAB4_TESTID"

log "Мониторинг ЛР 6 (Prometheus, cAdvisor, Grafana)"
bash ../lab6/scripts/run-lab6.sh up >/dev/null
cleanup() { log "Удаляю стенд $project"; "${dc[@]}" --profile k6 down --volumes --remove-orphans >/dev/null 2>&1 || true; }
trap cleanup EXIT

log "Стенд $project: PostgreSQL + API + telegram-worker + telegram-mock (задержка ${MOCK_LATENCY_MS} мс)"
"${dc[@]}" up --build -d --wait postgres telegram-mock api
"${dc[@]}" up -d telegram-worker
start="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
log "k6: ${VUS} студентов, ${DURATION} (фиксированная нагрузка). Grafana: http://127.0.0.1:${LAB6_GRAFANA_PORT:-3006}/d/lab4-studymate?var-testid=${LAB4_TESTID}"
rc=0
"${dc[@]}" run --rm --no-deps k6 > "reports/$LAB4_TESTID/k6.log" 2>&1 || rc=$?
end="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
sleep 8

notifications="$("${dc[@]}" exec -T postgres psql -U lab8 -d studymate_lab8 -At -F, -c \
  "SELECT kind, status, count(*) FROM telegram_notifications GROUP BY 1, 2 ORDER BY 1, 2" |
  python3 -c 'import json,sys; print(json.dumps([[k, s, int(n)] for k, s, n in (l.strip().split(",") for l in sys.stdin if l.strip())]))')"
pyrun() {
  docker run --rm --network lab6_monitoring -v "$LAB8/scripts:/scripts:ro,z" -v "$LAB8/../lab4/scripts:/lab4:ro,z" \
    -v "$LAB8/reports:/reports:z" --user "$(id -u):$(id -g)" python:3.13-slim python -I "$@"
}
pyrun /lab4/report.py --prometheus http://prometheus:9090 --testid "$LAB4_TESTID" --start "$start" --end "$end" \
  --scenario soak --out "/reports/$LAB4_TESTID/summary.json" >/dev/null
pyrun /scripts/load_summary.py --testid "$LAB4_TESTID" --start "$start" --end "$end" --notifications "$notifications" \
  --mock-latency-ms "$MOCK_LATENCY_MS" --dir "/reports/$LAB4_TESTID"
log "Отчёт: lab8/reports/$LAB4_TESTID/report.md (k6 exit=$rc)"
[[ $rc -eq 0 || $rc -eq 99 ]]
