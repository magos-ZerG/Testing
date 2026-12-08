#!/usr/bin/env bash
# Скриншот дашборда Grafana по прогону: lab4/reports/<testid>/dashboard.png
#   shot.sh <testid>            — интервал берётся из summary.json прогона
#   shot.sh <testid> <from_ms> <to_ms>
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
testid="$1"
summary="$ROOT/reports/$testid/summary.json"
if [[ $# -ge 3 ]]; then
  from="$2"; to="$3"
else
  from=$(python3 -c "import json,sys,datetime as d; s=json.load(open(sys.argv[1])); print(int(d.datetime.fromisoformat(s['start']).timestamp()*1000)-20000)" "$summary")
  to=$(python3 -c "import json,sys,datetime as d; s=json.load(open(sys.argv[1])); print(int(d.datetime.fromisoformat(s['end']).timestamp()*1000)+20000)" "$summary")
fi
mkdir -p "$ROOT/reports/$testid"
docker image inspect studymate-lab4-screenshot:latest >/dev/null 2>&1 || \
  docker build -q -t studymate-lab4-screenshot:latest -f "$ROOT/Dockerfile.screenshot" "$ROOT"
docker run --rm --network lab4_monitoring --ipc=host \
  --cpuset-cpus "${LAB4_CPUSET_MON:-8-11}" --user "$(id -u):$(id -g)" -e HOME=/tmp -e LANG=C.UTF-8 \
  -e SHOT_TZ="$(timedatectl show -p Timezone --value 2>/dev/null || echo UTC)" \
  -v "$ROOT/scripts:/scripts:ro,z" -v "$ROOT/reports:/reports:z" \
  studymate-lab4-screenshot:latest \
  python3 /scripts/screenshot.py http://grafana:3000 "$testid" "$from" "$to" "/reports/$testid/dashboard.png"
