#!/usr/bin/env bash
# LR5: long-lived stand for MANUAL testing of 2FA / lockout / recovery.
#   bash lab5/scripts/demo.sh up | down | status
# API + Swagger UI: http://127.0.0.1:${LAB5_API_PORT:-8000}/docs
# Mailbox (codes):  http://127.0.0.1:${LAB5_MAIL_UI_PORT:-8025}
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
export COMPOSE_PROJECT_NAME=studymate_lab5_demo
export LAB5_API_PORT="${LAB5_API_PORT:-8000}" LAB5_MAIL_UI_PORT="${LAB5_MAIL_UI_PORT:-8025}"
export LAB5_JAEGER_PORT="${LAB5_JAEGER_PORT:-16687}"   # 16686 is taken by the LR6 monitoring stack
compose() { docker compose -f "$ROOT/lab5/docker-compose.e2e.yml" "$@"; }

# Secrets are generated for this stand only and live in this process (never printed or saved).
# The admin API is not needed for manual testing, so its token is simply never shown.
gen() { python3 -c 'import secrets; print(secrets.token_urlsafe(48))'; }
export LAB5_ADMIN_API_TOKEN="${LAB5_ADMIN_API_TOKEN:-$(gen)}" LAB5_JWT_SECRET="${LAB5_JWT_SECRET:-$(gen)}"
export LAB5_DB_PASSWORD="${LAB5_DB_PASSWORD:-$(gen)}"
export LAB5_DATABASE_URL="postgresql+psycopg://lab5:${LAB5_DB_PASSWORD}@postgres:5432/studymate_lab5"

case "${1:-}" in
  up)
    compose up --build -d --wait postgres mailpit api
    cat <<INFO

LR5 demo stand is running (2FA on, lock after 5 failures, password max age 90 days):
  Swagger UI (API):  http://127.0.0.1:${LAB5_API_PORT}/docs
  Mailbox (codes):   http://127.0.0.1:${LAB5_MAIL_UI_PORT}
  Traces (Jaeger):   http://127.0.0.1:${LAB5_JAEGER_PORT}
Stop and wipe all data:  make lab5-demo-down
INFO
    ;;
  down)
    compose down --volumes --remove-orphans
    echo 'LR5 demo stand removed (database and mailbox wiped).'
    ;;
  status)
    compose ps
    ;;
  *)
    echo 'Usage: lab5/scripts/demo.sh up|down|status' >&2
    exit 2
    ;;
esac
