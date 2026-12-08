#!/usr/bin/env bash
# LR7 demo: the pre-commit hook rejects commits that fail static analysis; --no-verify bypasses it.
# Works on a throw-away copy of the project (your repository and history are not touched).
#   bash lab7/scripts/precommit-demo.sh
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
[[ -x "$ROOT/.venv/bin/pre-commit" ]] || { echo "Run 'make lab7-setup' first" >&2; exit 1; }
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
rsync -a --exclude .venv --exclude .git --exclude .mypy_cache --exclude .ruff_cache \
  --exclude build/ --exclude .gradle/ --exclude .kotlin/ --exclude "*/reports/*" "$ROOT/" "$WORK/"
ln -s "$ROOT/.venv" "$WORK/.venv"
cd "$WORK"
git init -q -b main && git config user.name "LR7 demo" && git config user.email "demo@example.invalid"
.venv/bin/pre-commit install >/dev/null

step() { printf '\n\033[1;36m================ %s\033[0m\n' "$1"; }
try_commit() {
  if git commit -m "$1"; then echo ">>> COMMIT CREATED: $(git log --oneline -1)"; else echo ">>> COMMIT REJECTED (exit $?)"; fi
}

step "1. Clean commit of the whole project"
git add -A && try_commit "Initial import" | tail -2

step "2. A function with cyclomatic complexity 11"
python3 - <<'PY'
lines = ["def grade(score: int) -> str:"]
for limit, mark in [(95, "A+"), (90, "A"), (85, "B+"), (80, "B"), (75, "C+"), (70, "C"), (65, "D+"), (60, "D"),
                    (55, "E"), (50, "E-")]:
    lines += [f"    if score > {limit}:", f'        return "{mark}"']
lines.append('    return "F"')
open("server/app/utils/grading.py", "w").write("\n".join(lines) + "\n")
PY
git add server/app/utils/grading.py && try_commit "Add grading"

step "3. Type error (a str function returns int)"
printf 'def grade(score: int) -> str:\n    return score * 2\n' > server/app/utils/grading.py
git add server/app/utils/grading.py && try_commit "Add grading"

step "4. Code style violations (unused import, formatting)"
printf 'import os\ndef grade( score:int )->str :\n    return "A" if score>90 else "B"\n' > server/app/utils/grading.py
git add server/app/utils/grading.py && try_commit "Add grading"

step "4b. Kotlin (mobile-app): a function with cyclomatic complexity 11"
K=mobile-app/domain/src/main/java/com/z23u184/studymate/domain/Grading.kt
python3 - "$K" <<'PY'
import sys
lines = ["package com.z23u184.studymate.domain", "", "fun grade(score: Int): String {"]
for limit, mark in [(95, "A+"), (90, "A"), (85, "B+"), (80, "B"), (75, "C+"), (70, "C"), (65, "D+"), (60, "D"),
                    (55, "E"), (50, "E-")]:
    lines += [f"    if (score > {limit}) return \"{mark}\""]
lines += ['    return "F"', "}"]
open(sys.argv[1], "w").write("\n".join(lines) + "\n")
PY
git add "$K" && try_commit "Add Kotlin grading"
git rm -q --cached "$K" && rm -f "$K"

step "5. The same broken file with --no-verify"
git commit -q --no-verify -m "Add grading (checks skipped on purpose)" && echo ">>> COMMIT CREATED with --no-verify: $(git log --oneline -1)"
