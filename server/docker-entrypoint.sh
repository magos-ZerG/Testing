#!/usr/bin/env bash
set -e

python - <<'PY'
import time
from sqlalchemy import create_engine, text
from app.core.config import settings

last_error = None
for attempt in range(60):
    try:
        engine = create_engine(settings.database_url, pool_pre_ping=True)
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        print("Database is ready")
        break
    except Exception as exc:
        last_error = exc
        print(f"Waiting for database... attempt {attempt + 1}/60: {exc}")
        time.sleep(2)
else:
    raise SystemExit(f"Database did not become ready in time: {last_error}")
PY

# LR6: shared directory for prometheus_client multiprocess metrics (all uvicorn workers).
export PROMETHEUS_MULTIPROC_DIR="${PROMETHEUS_MULTIPROC_DIR:-/tmp/prometheus-multiproc}"
rm -rf "$PROMETHEUS_MULTIPROC_DIR" && mkdir -p "$PROMETHEUS_MULTIPROC_DIR"

# UVICORN_WORKERS is used by the LR4 load-test stand (default: single worker as before).
exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers "${UVICORN_WORKERS:-1}"
