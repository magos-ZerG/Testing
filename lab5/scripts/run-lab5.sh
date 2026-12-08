#!/usr/bin/env bash
# StudyMate LR5: BDD (behave) E2E tests of authentication on a disposable stand:
# PostgreSQL + FastAPI + Mailpit (2FA by e-mail). Reports: lab5/reports/.
#
#   bash lab5/scripts/run-lab5.sh [behave args]     e.g. --tags=@lockout
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
LAB5="$ROOT/lab5"
REPORTS="$LAB5/reports"
export COMPOSE_PROJECT_NAME="studymate_lab5_${CI_JOB_ID:-$(date +%s)_$$}"
# shellcheck source=../../lab2/scripts/host-user.sh
source "$ROOT/lab2/scripts/host-user.sh"
export LAB5_UID="${LAB5_UID:-$HOST_UID}" LAB5_GID="${LAB5_GID:-$HOST_GID}"
compose() { docker compose -f "$LAB5/docker-compose.e2e.yml" "$@"; }
repair_ownership "$REPORTS"

# ------------------------------------------------------------------ secrets
# Priority: environment (GitHub Actions secrets / GitLab CI masked variables) -> OS keyring -> ephemeral.
# Values are only exported to this process tree; they are never printed or written to disk.
resolve_secret() {
  local name="$1" var value source
  var="LAB5_${name^^}"
  if [[ -n "${!var:-}" ]]; then
    source='environment (CI/CD variable)'
  elif value="$(python3 "$LAB5/scripts/lab5_secrets.py" get "$name" 2>/dev/null)" && [[ -n "$value" ]]; then
    printf -v "$var" '%s' "$value"
    source='OS keyring'
  else
    printf -v "$var" '%s' "$(python3 -c 'import secrets; print(secrets.token_urlsafe(48))')"
    source='ephemeral (generated for this run only)'
  fi
  export "${var?}"
  # GitHub masks repository secrets itself; values from the keyring or generated here are masked explicitly.
  if [[ "${GITHUB_ACTIONS:-}" == true ]]; then echo "::add-mask::${!var}"; fi
  printf '  %-16s <- %s\n' "$name" "$source"
}

echo 'Secrets:'
resolve_secret admin_api_token
resolve_secret jwt_secret
resolve_secret db_password
LAB5_DATABASE_URL="postgresql+psycopg://lab5:$(python3 -c 'import os, urllib.parse; print(urllib.parse.quote(os.environ["LAB5_DB_PASSWORD"], safe=""))')@postgres:5432/studymate_lab5"
export LAB5_DATABASE_URL

# ------------------------------------------------------------------ reports
mkdir -p "$REPORTS/junit" "$REPORTS/allure-results" "$REPORTS/history"
mkdir -p "$REPORTS/traces"
find "$REPORTS/junit" "$REPORTS/allure-results" "$REPORTS/traces" -mindepth 1 -maxdepth 1 -exec rm -rf {} +
rm -f "$REPORTS/api.log" "$REPORTS/behave.log"

leak_check() {
  # Requirement: no password/token may end up in CI artifacts.
  local var leaked=0
  for var in LAB5_ADMIN_API_TOKEN LAB5_JWT_SECRET LAB5_DB_PASSWORD; do
    if grep -rqF -- "${!var}" "$REPORTS" 2>/dev/null; then
      echo "ERROR: value of $var found in $REPORTS" >&2
      leaked=1
    fi
  done
  # Any issued JWT (access token) in test output is a leak, even if its value is unknown here.
  if grep -rqE 'eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.' \
       "$REPORTS/behave.log" "$REPORTS/api.log" "$REPORTS/junit" "$REPORTS/allure-results" "$REPORTS/traces" 2>/dev/null; then
    echo "ERROR: JWT access token found in $REPORTS" >&2
    leaked=1
  fi
  if [[ "$leaked" == 0 ]]; then
    echo 'Secret leak check: OK (no secret values in reports)'
  elif [[ -n "${CI:-}" ]]; then
    # CI uploads reports as artifacts even for failed jobs: never publish a leaked secret.
    find "$REPORTS" -mindepth 1 -delete
    echo 'Reports removed by run-lab5.sh: a secret value was found in them.' > "$REPORTS/SECRET-LEAK.txt"
    echo 'ERROR: reports wiped to keep the leaked value out of CI artifacts' >&2
  fi
  return "$leaked"
}

finalize() {
  local status=$?
  trap - EXIT INT TERM
  compose logs --no-color api api-short-otp > "$REPORTS/api.log" 2>&1 || :
  compose down --volumes --remove-orphans >/dev/null 2>&1 || :
  python3 "$LAB5/scripts/allure_suites.py" "$REPORTS/allure-results" || :
  if ! compose run --build --rm --no-deps report; then
    echo 'WARNING: Allure HTML generation failed; JUnit/raw Allure results are preserved' >&2
  fi
  compose down --volumes --remove-orphans >/dev/null 2>&1 || :
  leak_check || status=1
  repair_ownership "$REPORTS"  # under sudo, tee/compose logs above create root-owned files
  if [[ "$status" == 0 ]]; then
    printf '\nLR5 BDD E2E PASSED. Reports: %s\n' "$REPORTS"
    printf 'Traces (LR6): %s/traces/index.md\n' "$REPORTS"
  else
    printf '\nLR5 BDD E2E FAILED (exit %s). Reports: %s\n' "$status" "$REPORTS" >&2
  fi
  exit "$status"
}
trap finalize EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# ------------------------------------------------------------------ run
echo '=== Starting disposable stand: PostgreSQL + Mailpit + Jaeger + FastAPI (+ short-OTP instance) ==='
compose up --build -d --wait postgres mailpit api api-short-otp

echo '=== behave: authentication features ==='
compose run --build --rm bdd behave \
  -f allure_behave.formatter:AllureFormatter -o /reports/allure-results \
  -f pretty \
  "$@" 2>&1 | tee "$REPORTS/behave.log"
exit "${PIPESTATUS[0]}"
