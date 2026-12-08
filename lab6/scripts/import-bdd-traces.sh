#!/usr/bin/env bash
# Loads the traces of the last `make lab5` run (lab5/reports/traces/NN-*.json, OTLP JSON fetched
# from the BDD stand's Jaeger, which is removed with the stand) into the LR6 Jaeger (make lab6-up),
# so the BDD scenarios can be opened in http://127.0.0.1:16686 next to the load-test traces.
# The LR6 Jaeger keeps traces in memory: after `make lab6-down` run this again.
set -euo pipefail
cd "$(dirname "$0")/../.."

TRACES=lab5/reports/traces
JAEGER_PORT="${LAB6_JAEGER_PORT:-16686}"
compgen -G "$TRACES/[0-9]*.json" >/dev/null || { echo "No traces in $TRACES: run 'make lab5' first." >&2; exit 1; }
docker network inspect lab6_monitoring >/dev/null 2>&1 \
  && curl -fsS "http://127.0.0.1:$JAEGER_PORT/" >/dev/null 2>&1 \
  || { echo "LR6 Jaeger is not running: run 'make lab6-up' first." >&2; exit 1; }

tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
# The export is the Jaeger API v3 answer {"result": {...}}; the OTLP receiver wants what is inside.
python3 -I - "$TRACES" "$tmp" <<'PY'
import json, pathlib, sys
src, dst = map(pathlib.Path, sys.argv[1:])
for f in sorted(src.glob("[0-9]*.json")):
    data = json.loads(f.read_text(encoding="utf-8"))
    (dst / f.name).write_text(json.dumps(data.get("result", data)), encoding="utf-8")
PY
chmod -R a+rX "$tmp"

docker run --rm --network lab6_monitoring -v "$tmp:/t:ro,z" curlimages/curl:8.11.1 sh -c '
  ok=0; failed=0
  for f in /t/*.json; do
    code=$(curl -s -o /dev/null -w "%{http_code}" -H "Content-Type: application/json" --data-binary @"$f" http://jaeger:4318/v1/traces)
    if [ "$code" = 200 ]; then ok=$((ok + 1)); else failed=$((failed + 1)); echo "  $(basename "$f"): HTTP $code" >&2; fi
  done
  echo "Imported $ok traces ($failed failed)."
  [ "$failed" = 0 ]'

echo "Jaeger: http://127.0.0.1:$JAEGER_PORT  (service studymate-bdd-tests; or paste a Trace ID from $TRACES/index.md)"
