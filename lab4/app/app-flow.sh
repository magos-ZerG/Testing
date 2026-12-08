# shellcheck shell=bash
# ЛР 4 — полный флоу через мобильное приложение (подключается из run-lab4.sh при APP=1).
#
# Во время прогона k6 (нагрузка N пользователей на сервер) настоящее приложение StudyMate на Android
# многократно проходит пользовательский сценарий через UI (Lab4FullFlowLoadTest), а app_exporter.py
# отправляет время шагов, HTTP на клиенте, холодный старт, CPU/память процесса в Prometheus.
#
# Переменные:
#   LAB4_ANDROID_SERIAL=emulator-5554  устройство adb
#   LAB4_AVD=Medium_Phone_API_35       AVD для эмулятора (запускается, если устройства нет)
#   LAB4_CPUSET_EMU=12-15              ядра эмулятора (не пересекаются с API/БД/k6/мониторингом)
#   LAB4_EMU_GPU=host                  рендеринг (headless swiftshader на этом хосте падает)
#   LAB4_COLD_STARTS=10                сколько холодных стартов замерить в начале прогона
#   LAB4_APP_THINK_SCALE=1             множитель пауз пользователя в приложении
#
# Физический телефон по USB: LAB4_ANDROID_SERIAL=<serial из adb devices>. Приложение собирается с адресом
# http://127.0.0.1:8000/, а `adb reverse tcp:8000 tcp:8000` пробрасывает его на API хоста. Анимации на время
# прогона выключаются и затем возвращаются. Телефон должен быть разблокирован.

APP_SERIAL="${LAB4_ANDROID_SERIAL:-emulator-5554}"
APP_PKG="com.z23u184.studymate.app"
APP_MOBILE="$(cd "$ROOT/../mobile-app" && pwd)"
APP_APK="$APP_MOBILE/app/build/outputs/apk/debug/app-debug.apk"
APP_TEST_APK="$APP_MOBILE/app/build/outputs/apk/androidTest/debug/app-debug-androidTest.apk"
APP_EMU_STARTED=0
if [[ "$APP_SERIAL" == emulator-* ]]; then APP_PHYSICAL=0; else APP_PHYSICAL=1; fi
if [[ "$APP_PHYSICAL" == 1 ]]; then APP_SERVER_URL="http://127.0.0.1:8000/"; else APP_SERVER_URL="http://10.0.2.2:8000/"; fi
APP_URL_MARK="$APP_MOBILE/app/build/outputs/apk/.lab4-server-url"
APP_SAVED_ANIM=""
APP_EXPORTER_PID=""
APP_INSTR_PID=""

app_adb() { adb -s "$APP_SERIAL" "$@"; }

app_build() {
  # Без метки считаем, что APK собран под эмулятор (так было до появления метки).
  local built; built="$(cat "$APP_URL_MARK" 2>/dev/null || echo "http://10.0.2.2:8000/")"
  if [[ -f "$APP_APK" && -f "$APP_TEST_APK" && "$built" == "$APP_SERVER_URL" && "${LAB4_APP_REBUILD:-0}" != 1 ]]; then return; fi
  log "Сборка APK приложения и инструментального теста (Gradle), сервер $APP_SERVER_URL"
  (cd "$APP_MOBILE" && ANDROID_HOME="${ANDROID_HOME:-$HOME/Android/Sdk}" \
    taskset -c "${LAB4_CPUSET_MON:-8-11},${LAB4_CPUSET_EMU:-12-15}" \
    ./gradlew --console=plain -q -Pstudymate.serverUrl="$APP_SERVER_URL" :app:assembleDebug :app:assembleDebugAndroidTest)
  echo "$APP_SERVER_URL" > "$APP_URL_MARK"
}

app_phone_setup() {
  log "Телефон $APP_SERIAL ($(app_adb shell getprop ro.product.model | tr -d '\r'), Android $(app_adb shell getprop ro.build.version.release | tr -d '\r'))"
  app_adb reverse tcp:8000 tcp:8000 >/dev/null
  local s v saved=""
  for s in window_animation_scale transition_animation_scale animator_duration_scale; do
    v="$(app_adb shell settings get global "$s" | tr -d '\r')"
    saved+="$s=$v "
    app_adb shell settings put global "$s" 0
  done
  APP_SAVED_ANIM="$saved"
  app_adb shell svc power stayon usb >/dev/null 2>&1 || true
  app_adb shell input keyevent KEYCODE_WAKEUP >/dev/null 2>&1 || true
  app_adb shell wm dismiss-keyguard >/dev/null 2>&1 || true
}

app_phone_restore() {
  [[ "$APP_PHYSICAL" == 1 && -n "$APP_SAVED_ANIM" ]] || return 0
  log "Телефон: возвращаю анимации, убираю adb reverse"
  local kv
  for kv in $APP_SAVED_ANIM; do
    [[ "${kv#*=}" == null ]] && app_adb shell settings delete global "${kv%%=*}" >/dev/null 2>&1 \
      || app_adb shell settings put global "${kv%%=*}" "${kv#*=}" >/dev/null 2>&1 || true
  done
  app_adb shell svc power stayon false >/dev/null 2>&1 || true
  app_adb reverse --remove tcp:8000 >/dev/null 2>&1 || true
  APP_SAVED_ANIM=""
}

app_device_up() {
  if [[ "$APP_PHYSICAL" == 1 ]]; then
    [[ "$(app_adb get-state 2>/dev/null)" == device ]] || { log "Телефон $APP_SERIAL не подключён (adb devices)"; return 1; }
    app_phone_setup
    return
  fi
  if [[ "$(app_adb get-state 2>/dev/null)" == device ]]; then
    log "Устройство $APP_SERIAL уже подключено — используем его (данные приложения будут очищены)"
    return
  fi
  local emu="${ANDROID_HOME:-$HOME/Android/Sdk}/emulator/emulator"
  local port="${APP_SERIAL#emulator-}"
  log "Запуск эмулятора ${LAB4_AVD:-Medium_Phone_API_35} с чистыми данными (-wipe-data), ядра ${LAB4_CPUSET_EMU:-12-15}"
  nohup taskset -c "${LAB4_CPUSET_EMU:-12-15}" "$emu" -avd "${LAB4_AVD:-Medium_Phone_API_35}" -port "$port" \
    -qt-hide-window -no-audio -no-boot-anim -no-snapshot -wipe-data -gpu "${LAB4_EMU_GPU:-host}" \
    -memory 2048 -cores 4 > "reports/$LAB4_TESTID/emulator.log" 2>&1 &
  APP_EMU_STARTED=1
  for _ in $(seq 1 200); do
    [[ "$(app_adb shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" == 1 ]] && break
    sleep 3
  done
  [[ "$(app_adb shell getprop sys.boot_completed 2>/dev/null | tr -d '\r')" == 1 ]] || { log "Эмулятор не загрузился"; return 1; }
  # Отключаем анимации — они не относятся к измеряемой работе приложения и мешают тесту UI.
  for s in window_animation_scale transition_animation_scale animator_duration_scale; do app_adb shell settings put global "$s" 0; done
  app_adb shell svc power stayon true || true
  log "Эмулятор загружен"
}

app_prepare() {
  app_build
  app_device_up
  app_adb install -r -g "$APP_APK" >/dev/null
  app_adb install -r -g "$APP_TEST_APK" >/dev/null
  app_adb shell pm clear "$APP_PKG" >/dev/null
}

# Ждём, пока k6 закончит setup() и начнёт сценарий (появились VU).
app_wait_k6() {
  local q="max(k6_vus{testid=\"$LAB4_TESTID\"})"
  for _ in $(seq 1 600); do
    v=$(curl -fsS "http://127.0.0.1:$PROM_PORT/api/v1/query" --data-urlencode "query=$q" 2>/dev/null \
        | python3 -c 'import json,sys; r=json.load(sys.stdin)["data"]["result"]; print(r[0]["value"][1] if r else 0)' 2>/dev/null || echo 0)
    [[ "${v%.*}" -gt 0 ]] 2>/dev/null && return 0
    sleep 2
  done
  return 1
}

app_start() {
  local dir="reports/$LAB4_TESTID"
  log "Приложение: экспортер метрик + ${LAB4_COLD_STARTS:-10} холодных стартов"
  python3 app/app_exporter.py --testid "$LAB4_TESTID" --serial "$APP_SERIAL" \
    --pushgateway "http://127.0.0.1:${LAB4_PUSHGATEWAY_PORT:-9091}" --prometheus "http://127.0.0.1:$PROM_PORT" \
    --events "$dir/app-events.jsonl" --cold-starts "${LAB4_COLD_STARTS:-10}" --ready-file "$dir/.app-ready" \
    > "$dir/app-exporter.log" 2>&1 &
  APP_EXPORTER_PID=$!
  for _ in $(seq 1 180); do [[ -f "$dir/.app-ready" ]] && break; sleep 1; done
  log "Приложение: пользовательский флоу через UI (Lab4FullFlowLoadTest) до конца прогона k6"
  app_adb shell am instrument -w -r \
    -e class "$APP_PKG.lab4.Lab4FullFlowLoadTest" -e lab4_duration_s 86400 \
    -e lab4_run_id "$LAB4_TESTID" -e lab4_think_scale "${LAB4_APP_THINK_SCALE:-1}" \
    "$APP_PKG.test/androidx.test.runner.AndroidJUnitRunner" > "$dir/app-instrumentation.log" 2>&1 &
  APP_INSTR_PID=$!
}

app_stop() {
  [[ -n "$APP_INSTR_PID" ]] && { app_adb shell am force-stop "$APP_PKG" >/dev/null 2>&1 || true; kill "$APP_INSTR_PID" 2>/dev/null || true; }
  if [[ -n "$APP_EXPORTER_PID" ]]; then
    sleep 3
    kill -TERM "$APP_EXPORTER_PID" 2>/dev/null || true
    wait "$APP_EXPORTER_PID" 2>/dev/null || true
    sleep 5  # Prometheus снимает последние значения из Pushgateway
    curl -fsS -X DELETE "http://127.0.0.1:${LAB4_PUSHGATEWAY_PORT:-9091}/metrics/job/lab4_app/testid/$LAB4_TESTID" >/dev/null 2>&1 || true
  fi
  APP_INSTR_PID="" APP_EXPORTER_PID=""
}

app_cleanup() {
  app_stop
  app_phone_restore
  if [[ "$APP_EMU_STARTED" == 1 ]]; then
    log "Останавливаю эмулятор"
    app_adb emu kill >/dev/null 2>&1 || true
    APP_EMU_STARTED=0
if [[ "$APP_SERIAL" == emulator-* ]]; then APP_PHYSICAL=0; else APP_PHYSICAL=1; fi
if [[ "$APP_PHYSICAL" == 1 ]]; then APP_SERVER_URL="http://127.0.0.1:8000/"; else APP_SERVER_URL="http://10.0.2.2:8000/"; fi
APP_URL_MARK="$APP_MOBILE/app/build/outputs/apk/.lab4-server-url"
APP_SAVED_ANIM=""
  fi
}
