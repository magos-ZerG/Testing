#!/usr/bin/env bash
# ЛР 8 — интеграция StudyMate с Telegram Bot API.
#
#   run-lab8.sh e2e  [mock|real]        — E2E-тесты на свежем стенде (по умолчанию mock)
#   run-lab8.sh demo [mock|real] up     — стенд для демонстрации (Swagger :8000, mock UI :8081)
#   run-lab8.sh demo [mock|real] down   — остановить демо-стенд
#   run-lab8.sh chat-id                 — узнать chat_id своего чата с реальным ботом (для telegram.real.env)
#   run-lab8.sh load                    — нагрузочный тест ЛР 4 (фиксированная нагрузка) с mock-сервером
#
# Режим выбирается ТОЛЬКО конфигурацией: lab8/config/telegram.<mode>.env
#   mock — TELEGRAM_API_BASE_URL=http://telegram-mock:8000
#   real — TELEGRAM_API_BASE_URL=https://api.telegram.org + токен бота (файл в .gitignore)
set -euo pipefail

LAB8="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$LAB8"
log() { printf '\033[1;32m[lab8]\033[0m %s\n' "$*"; }
die() { printf '\033[1;31m[lab8]\033[0m %s\n' "$*" >&2; exit 1; }

load_config() {
  # $2 = "no-chat": chat_id is not required (the chat-id helper is what finds it).
  local mode="$1" file="config/telegram.$1.env" need_chat="${2:-chat}"
  case "$mode" in mock|real) ;; *) die "mode must be mock or real" ;; esac
  if [[ "$mode" == real && ! -f "$file" ]]; then
    if [[ -n "${TELEGRAM_BOT_TOKEN:-}" && -n "${TELEGRAM_TEST_CHAT_ID:-}" ]]; then
      # CI: the token comes from masked CI/CD variables; defaults from the template.
      local token="$TELEGRAM_BOT_TOKEN" chat="$TELEGRAM_TEST_CHAT_ID"
      file="config/telegram.real.env.example"
      set -a; source "$file"; set +a
      TELEGRAM_BOT_TOKEN="$token" TELEGRAM_TEST_CHAT_ID="$chat"
      export TELEGRAM_TEST_CHAT_ID
      file="CI/CD variables"
    else
      die "Нет $file. Скопируйте config/telegram.real.env.example в $file и впишите TELEGRAM_BOT_TOKEN и TELEGRAM_TEST_CHAT_ID."
    fi
  fi
  [[ "$file" == "CI/CD variables" ]] || {
  set -a
  # shellcheck disable=SC1090
  source "$file"
  set +a
  }
  [[ -n "${TELEGRAM_BOT_TOKEN:-}" ]] || die "TELEGRAM_BOT_TOKEN пуст в $file"
  [[ "$mode" == mock || "$need_chat" == no-chat || -n "${TELEGRAM_TEST_CHAT_ID:-}" ]] || die "TELEGRAM_TEST_CHAT_ID пуст: make lab8-chat-id подскажет его"
  # The token goes to containers as a Docker secret, not as an environment variable.
  export LAB8_TELEGRAM_BOT_TOKEN="$TELEGRAM_BOT_TOKEN"
  unset TELEGRAM_BOT_TOKEN
  export LAB8_TELEGRAM="$mode"
  log "Telegram: режим $mode, TELEGRAM_API_BASE_URL=$TELEGRAM_API_BASE_URL (конфиг $file)"
}

stand_secrets() {
  gen() { python3 -c 'import secrets; print(secrets.token_urlsafe(40))'; }
  export LAB8_DB_PASSWORD="${LAB8_DB_PASSWORD:-$(gen)}" LAB8_JWT_SECRET="${LAB8_JWT_SECRET:-$(gen)}"
  export LAB8_ADMIN_API_TOKEN="${LAB8_ADMIN_API_TOKEN:-$(gen)}"
  export LAB8_DATABASE_URL="postgresql+psycopg://lab8:${LAB8_DB_PASSWORD}@postgres:5432/studymate_lab8"
  export LAB8_UID="$(id -u)" LAB8_GID="$(id -g)"
}

profiles() { [[ "$LAB8_TELEGRAM" == mock ]] && echo "--profile mock" || true; }

leak_check() {
  if grep -rqF -- "$LAB8_TELEGRAM_BOT_TOKEN" reports 2>/dev/null; then
    log "ОШИБКА: токен бота найден в lab8/reports" >&2
    return 1
  fi
  log "Проверка утечки токена: OK (токена нет в отчётах и логах)"
}

e2e() {
  E2E_MODE="${1:-mock}"
  local mode="$E2E_MODE"
  load_config "$mode"
  stand_secrets
  export COMPOSE_PROJECT_NAME="studymate_lab8_e2e_${mode}_${CI_JOB_ID:-$$}"
  # Global (not local): the EXIT trap runs after this function has returned.
  E2E_DC=(docker compose $(profiles) --profile tests -f docker-compose.yml)
  local dc=("${E2E_DC[@]}")
  mkdir -p reports
  rm -f "reports/e2e-$mode.xml" "reports/stand-$mode.log"
  finalize() {
    local rc=$?
    "${E2E_DC[@]}" logs --no-color api telegram-worker > "reports/stand-$E2E_MODE.log" 2>&1 || true
    "${E2E_DC[@]}" down --volumes --remove-orphans >/dev/null 2>&1 || log "WARN: стенд не удалён"
    leak_check || rc=1
    if [[ $rc -eq 0 ]]; then log "E2E ($E2E_MODE) PASSED. Отчёт: lab8/reports/e2e-$E2E_MODE.xml"
    else log "E2E ($E2E_MODE) FAILED (exit $rc)"; fi
    exit "$rc"
  }
  trap finalize EXIT
  log "Стенд: PostgreSQL + API + telegram-worker$([[ $mode == mock ]] && echo ' + telegram-mock')"
  "${dc[@]}" up --build -d --wait postgres api $([[ $mode == mock ]] && echo telegram-mock)
  "${dc[@]}" up -d telegram-worker
  "${dc[@]}" run --build --rm tests python -m pytest tests -v -p no:cacheprovider \
    --junitxml="/reports/e2e-$mode.xml" -o junit_suite_name="lab8-e2e-$mode"
}

demo() {
  local mode="${1:-mock}" action="${2:-up}"
  load_config "$mode"
  stand_secrets
  export COMPOSE_PROJECT_NAME="studymate_lab8_demo"
  export LAB8_API_PORT="${LAB8_API_PORT:-8000}" LAB8_MOCK_PORT="${LAB8_MOCK_PORT:-8081}"
  local dc=(docker compose --profile mock -f docker-compose.yml)
  if [[ "$action" == down ]]; then
    "${dc[@]}" down --volumes --remove-orphans
    log "Демо-стенд удалён"
    return
  fi
  "${dc[@]}" up --build -d --wait postgres api $([[ $mode == mock ]] && echo telegram-mock)
  "${dc[@]}" up -d telegram-worker
  log "Демо ($mode) запущено:"
  log "  Swagger UI StudyMate:  http://127.0.0.1:$LAB8_API_PORT/docs"
  [[ "$mode" == mock ]] && log "  Telegram mock (сообщения бота, «написать боту»): http://127.0.0.1:$LAB8_MOCK_PORT/"
  [[ "$mode" == real ]] && log "  Сообщения приходят в Telegram, бот: GET /api/v1/telegram/bot"
  log "  Остановить: make lab8-demo-down"
}

chat_id() {
  load_config real no-chat
  log "Напишите что-нибудь своему боту в Telegram, затем подождите до 30 с..."
  docker run --rm -i -e TOKEN="$LAB8_TELEGRAM_BOT_TOKEN" -e BASE="$TELEGRAM_API_BASE_URL" python:3.12-slim python - <<'PY'
import json
import os
import urllib.error
import urllib.request

url = f"{os.environ['BASE']}/bot{os.environ['TOKEN']}/getUpdates?timeout=30"
try:
    data = json.load(urllib.request.urlopen(url, timeout=40))
except urllib.error.HTTPError as exc:  # the URL contains the token: print only Telegram's answer
    print(f"Telegram ответил {exc.code}: {exc.read().decode(errors='replace')}")
    raise SystemExit(1) from None
chats = {}
for update in data.get("result", []):
    chat = (update.get("message") or {}).get("chat")
    if chat:
        chats[chat["id"]] = chat.get("username") or chat.get("first_name")
if chats:
    for chat_id, name in chats.items():
        print(f"chat_id={chat_id}  ({name})  -> впишите в TELEGRAM_TEST_CHAT_ID")
else:
    print("Нет сообщений: напишите боту в Telegram и повторите (демо-стенд должен быть остановлен).")
PY
}

cmd="${1:-help}"; shift || true
case "$cmd" in
  e2e) e2e "${1:-mock}" ;;
  demo) demo "${1:-mock}" "${2:-up}" ;;
  chat-id) chat_id ;;
  load) bash "$LAB8/scripts/load-lab8.sh" "$@" ;;
  *) sed -n '2,13p' "$0" ;;
esac
