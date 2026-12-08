#!/usr/bin/env bash
# LR7: detekt (Kotlin static analysis + ktlint rules) for mobile-app, without Gradle.
# The pinned detekt-cli / detekt-formatting jars are downloaded once from Maven Central into
# ~/.cache/studymate-detekt and verified by SHA-256. Java 17+ is used from the host, or a JRE container.
#   tools/detekt.sh                 - check the whole mobile-app (also: make lab7-kotlin)
#   tools/detekt.sh FILE...         - check only these files (pre-commit passes the staged *.kt / *.kts)
#   DETEKT_FIX=1 tools/detekt.sh    - also apply ktlint's automatic formatting fixes
#   DETEKT_REPORTS=DIR              - write html / sarif / txt / xml reports into DIR
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
VERSION=1.23.8
CLI_SHA=3afe89a11120303c73c9bdda3d8fe558dd9070a6937d27819ddc04b275381245
FMT_SHA=a18a3f680d232ad746ccec3d5a251776ce39131b395c455b92e1bb0a9e8fb6ba
CACHE="${DETEKT_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/studymate-detekt}"
MAVEN=https://repo1.maven.org/maven2/io/gitlab/arturbosch/detekt

fetch() {  # name sha256 classifier
  local file="$CACHE/$1-$VERSION$3.jar" tmp
  if [[ ! -f "$file" ]] || ! echo "$2  $file" | sha256sum -c --status; then
    mkdir -p "$CACHE"
    # Several detekt processes may start at once (pre-commit runs hooks in parallel batches):
    # one downloads under the lock, the others wait and then reuse the verified jar.
    exec 9>"$CACHE/.lock"
    flock 9
    if [[ ! -f "$file" ]] || ! echo "$2  $file" | sha256sum -c --status; then
      echo "Downloading $1 $VERSION ..." >&2
      tmp="$(mktemp "$file.XXXXXX.part")"
      curl -fsSL --retry 3 -o "$tmp" "$MAVEN/$1/$VERSION/$1-$VERSION$3.jar" || { rm -f "$tmp"; exit 1; }
      echo "$2  $tmp" | sha256sum -c --status || { rm -f "$tmp"; echo "SHA-256 mismatch: $1" >&2; exit 1; }
      mv -f "$tmp" "$file"
    fi
    flock -u 9
  fi
  printf '%s' "$file"
}
CLI="$(fetch detekt-cli "$CLI_SHA" -all)"
FMT="$(fetch detekt-formatting "$FMT_SHA" "")"

if (($#)); then
  INPUT="$(IFS=,; echo "$*")"
else
  INPUT=mobile-app
fi
args=(--input "$INPUT" --excludes '**/build/**,**/.gradle/**,**/generated/**'
      --config mobile-app/config/detekt/detekt.yml --build-upon-default-config
      --plugins "$FMT" --base-path "$ROOT" --jvm-target 17)
[[ "${DETEKT_FIX:-0}" == 1 ]] && args+=(--auto-correct)
if [[ -n "${DETEKT_REPORTS:-}" ]]; then
  mkdir -p "$DETEKT_REPORTS"
  for kind in html sarif txt xml; do args+=(--report "$kind:$DETEKT_REPORTS/detekt.$kind"); done
fi

if command -v java >/dev/null 2>&1; then
  exec java -jar "$CLI" "${args[@]}"
fi
# No local Java: the same jar in a JRE container (project and cache mounted at the same paths).
exec docker run --rm -u "$(id -u):$(id -g)" -v "$ROOT:$ROOT:z" -v "$CACHE:$CACHE:ro,z" -w "$ROOT" \
  eclipse-temurin:21-jre java -jar "$CLI" "${args[@]}"
