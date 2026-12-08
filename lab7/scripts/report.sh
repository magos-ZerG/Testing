#!/usr/bin/env bash
# LR7: static analysis reports (also produced by the CI job as artifacts) -> lab7/reports/
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"
V=.venv/bin
OUT=lab7/reports
mkdir -p "$OUT"
PY_PATHS=(server lab2 lab4 lab5 lab6 tools)
rc=0
"$V/ruff" check --output-format=gitlab --exit-zero . > "$OUT/gl-code-quality-report.json"
"$V/ruff" check --statistics --exit-zero . > "$OUT/ruff-statistics.txt"
"$V/mypy" --junit-xml "$OUT/mypy-junit.xml" > "$OUT/mypy.txt" 2>&1 || rc=1
"$V/python" tools/complexity_check.py --json "$OUT/complexity.json" --top 10 > "$OUT/complexity.txt" 2>&1 || rc=1
"$V/radon" cc -s -a "${PY_PATHS[@]}" -e 'mobile-app/*,*/reports/*' > "$OUT/radon-cc.txt"
"$V/radon" cc -j "${PY_PATHS[@]}" -e 'mobile-app/*,*/reports/*' > "$OUT/radon-cc.json"
"$V/radon" hal -f -j "${PY_PATHS[@]}" -e 'mobile-app/*,*/reports/*' > "$OUT/radon-halstead.json"
"$V/radon" mi -s "${PY_PATHS[@]}" -e 'mobile-app/*,*/reports/*' > "$OUT/radon-mi.txt"
# Kotlin (mobile-app): detekt.html / .sarif / .txt / .xml
DETEKT_REPORTS="$OUT" bash tools/detekt.sh > "$OUT/detekt.log" 2>&1 || rc=1
tail -n 1 "$OUT/mypy.txt"
tail -n 1 "$OUT/complexity.txt"
grep -E "^Average complexity" "$OUT/radon-cc.txt" || true
if [[ -s "$OUT/detekt.txt" ]]; then echo "detekt: $(wc -l < "$OUT/detekt.txt") finding(s)"; else echo "detekt: no findings"; fi
echo "Reports: $ROOT/$OUT"
exit "$rc"
