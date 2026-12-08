# StudyMate Lab 2 - convenient entry points. Run from the project root.
# Containers write into the project as your user, so files never become root-owned (even with sudo).
# Better than sudo: add yourself to the docker group once (sudo usermod -aG docker $USER, then re-login).
SHELL := /bin/bash
.DEFAULT_GOAL := help

LAB2_SCRIPT := lab2/scripts/run-lab2.sh
LAB2_GRADLE_CACHE_VOLUME ?= studymate_lab2_gradle_cache
export LAB2_GRADLE_CACHE_VOLUME

.PHONY: help fix-perms all all-android build unit integration android android-device e2e report report-open report-serve capture cache-info cache-clear \
        lab4-up lab4-down lab4-ramp lab4-stress lab4-soak lab4-soak-err10 lab4-soak-err20 lab4-all lab4-list lab4-dashboard \
        lab4-ramp-app lab4-stress-app lab4-soak-app \
        lab5 lab5-2fa lab5-lockout lab5-recovery lab5-rotation lab5-otp-ttl lab5-devices lab5-demo-up lab5-demo-down lab5-secrets-init \
        lab6-up lab6-down lab6-run lab6-ramp lab6-stress lab6-soak lab6-all lab6-compare lab6-dashboard lab6-report-open lab5-secrets-status lab5-report-open

help:
	@printf '%s\n' \
	  'StudyMate Lab 2 targets:' \
	  '  make build          - assemble app + E2E test APK (separate build stage)' \
	  '  make unit           - Python + Android unit tests, JaCoCo' \
	  '  make integration    - SQL integration tests (2 repeats)' \
	  '  make android        - Android instrumented tests on a phone' \
	  '  make e2e            - emulator-only Android E2E + actual HTTP PCAP' \
	  '  make all            - unit -> integration -> Android app E2E (emulator required)' \
	  '  make all-android    - full cycle including tests on a phone' \
	  '  make report         - regenerate Allure report' \
	  '  make report-open    - serve report over HTTP and open browser (no sudo)' \
	  '  make report-serve   - serve report at http://127.0.0.1:8765 (no sudo)' \
	  '  make capture        - replay HTTP and capture PCAP' \
	  '  make cache-info     - inspect persistent Gradle cache volume' \
	  '  make cache-clear    - delete Gradle cache (next run re-downloads!)' \
	  '' \
	  'StudyMate Lab 4 (load testing: k6 + Prometheus + Grafana):' \
	  '  make lab4-up        - start monitoring, Grafana http://127.0.0.1:3000' \
	  '  make lab4-ramp      - stepwise load increase (LEVELS=10,25,... STEP=90s)' \
	  '  make lab4-stress    - overload + recovery (BASE_VUS, PEAK_VUS)' \
	  '  make lab4-soak      - long steady load (VUS, DURATION)' \
	  '  make lab4-soak-err10 / lab4-soak-err20 - soak with 10% / 20% invalid ops' \
	  '  make lab4-all       - ramp -> stress -> soak x3' \
	  '  make lab4-ramp-app / lab4-stress-app / lab4-soak-app - same + Android app full flow (emulator)' \
	  '  make lab4-list      - runs (testid) stored in Prometheus' \
	  '  make lab4-down      - stop monitoring (Prometheus data is kept)' \
	  '' \
	  'StudyMate Lab 5 (BDD E2E authentication: behave + Mailpit):' \
	  '  make lab5           - all features: 2FA, attempt limit, recovery, password rotation' \
	  '  make lab5-2fa / lab5-lockout / lab5-recovery / lab5-rotation / lab5-otp-ttl / lab5-devices - by tag' \
	  '  make lab5-demo-up / lab5-demo-down - stand for manual 2FA testing (Swagger + mailbox UI)' \
	  '  make lab5-secrets-init   - generate secrets into the OS keyring (optional)' \
	  '  make lab5-secrets-status - show which secrets are stored (no values)' \
	  '  make lab5-report-open    - serve LR5 Allure report (no sudo)' \
	  '' \
	  'StudyMate Lab 6 (tracing + logging overhead, LR4 scenarios x 4 variants):' \
	  '  make lab6-up / lab6-down   - monitoring+tracing: Grafana :3006, Prometheus :9096, Jaeger :16686' \
	  '  make lab6-soak|lab6-stress|lab6-ramp - one LR4 scenario in all 4 variants' \
	  '  make lab6-all              - ramp, stress, soak x (base, trace, extlog, trace-extlog)' \
	  '  make lab6-run SCENARIO=soak VARIANT=trace - single run' \
	  '  make lab6-compare          - rebuild lab6/reports/comparison.{md,html,json}' \
	  '  make lab6-report-open      - open the comparison report' \
	  '' \
	  'Files created by tests always belong to you, even under sudo.' \
	  '  make fix-perms      - give back files left root-owned by older runs (no sudo needed)'

fix-perms:
	@bash -c 'source lab2/scripts/host-user.sh && repair_ownership lab2/reports lab4/reports lab5/reports lab6/reports server mobile-app && repair_volume_ownership "$(LAB2_GRADLE_CACHE_VOLUME)" /gradle-home' && echo 'Ownership OK.'

all:
	@bash "$(LAB2_SCRIPT)" all

all-android:
	@RUN_ANDROID_DEVICE_TESTS=1 bash "$(LAB2_SCRIPT)" all

build:
	@bash "$(LAB2_SCRIPT)" build

unit:
	@bash "$(LAB2_SCRIPT)" unit

integration:
	@bash "$(LAB2_SCRIPT)" integration

android android-device:
	@bash "$(LAB2_SCRIPT)" android-device

e2e:
	@bash "$(LAB2_SCRIPT)" e2e

report:
	@bash "$(LAB2_SCRIPT)" report
	@printf '\nTo view report in browser: make report-open (WITHOUT sudo)\n'

report-open:
	@bash lab2/scripts/serve-report.sh --open

report-serve:
	@bash lab2/scripts/serve-report.sh

capture:
	@bash lab2/scripts/capture-traffic.sh

cache-info:
	@docker volume inspect "$(LAB2_GRADLE_CACHE_VOLUME)" \
	  --format 'Volume: {{.Name}} | Mountpoint: {{.Mountpoint}}' || \
	  { echo 'Gradle cache does not exist yet (created on first Android/Unit run).'; exit 1; }

cache-clear:
	@echo 'Removing shared Gradle downloads/cache: $(LAB2_GRADLE_CACHE_VOLUME)'
	@docker volume rm "$(LAB2_GRADLE_CACHE_VOLUME)"

# ---------------------------------------------------------------- Lab 4
LAB4_SCRIPT := lab4/scripts/run-lab4.sh

lab4-up:
	@bash "$(LAB4_SCRIPT)" up

lab4-down:
	@bash "$(LAB4_SCRIPT)" down

lab4-ramp:
	@bash "$(LAB4_SCRIPT)" ramp

lab4-stress:
	@bash "$(LAB4_SCRIPT)" stress

lab4-soak:
	@bash "$(LAB4_SCRIPT)" soak

lab4-soak-err10:
	@ERROR_RATE=0.1 bash "$(LAB4_SCRIPT)" soak

lab4-soak-err20:
	@ERROR_RATE=0.2 bash "$(LAB4_SCRIPT)" soak

lab4-all: lab4-ramp lab4-stress lab4-soak lab4-soak-err10 lab4-soak-err20

lab4-list:
	@bash "$(LAB4_SCRIPT)" list

lab4-dashboard:
	@python3 lab4/scripts/gen_dashboard.py

# Полный флоу: нагрузка k6 на сервер + настоящее Android-приложение на эмуляторе через UI.
lab4-ramp-app:
	@APP=1 bash "$(LAB4_SCRIPT)" ramp

lab4-stress-app:
	@APP=1 bash "$(LAB4_SCRIPT)" stress

lab4-soak-app:
	@APP=1 bash "$(LAB4_SCRIPT)" soak

# ---------------------------------------------------------------- Lab 5
LAB5_SCRIPT := lab5/scripts/run-lab5.sh

lab5:
	@bash "$(LAB5_SCRIPT)"

lab5-2fa:
	@bash "$(LAB5_SCRIPT)" --tags=@2fa

lab5-lockout:
	@bash "$(LAB5_SCRIPT)" --tags=@lockout

lab5-recovery:
	@bash "$(LAB5_SCRIPT)" --tags=@recovery

lab5-rotation:
	@bash "$(LAB5_SCRIPT)" --tags=@password-rotation

lab5-otp-ttl:
	@bash "$(LAB5_SCRIPT)" --tags=@otp-ttl

lab5-devices:
	@bash "$(LAB5_SCRIPT)" --tags=@devices

lab5-demo-up:
	@bash lab5/scripts/demo.sh up

lab5-demo-down:
	@bash lab5/scripts/demo.sh down

lab5-secrets-init:
	@python3 lab5/scripts/lab5_secrets.py init

lab5-secrets-status:
	@python3 lab5/scripts/lab5_secrets.py status

lab5-report-open:
	@REPORT_DIR="$(CURDIR)/lab5/reports/allure-report" bash lab2/scripts/serve-report.sh --open

# ---------------------------------------------------------------- Lab 6
LAB6_SCRIPT := lab6/scripts/run-lab6.sh

lab6-up:
	@bash "$(LAB6_SCRIPT)" up

lab6-down:
	@bash "$(LAB6_SCRIPT)" down

lab6-run:
	@bash "$(LAB6_SCRIPT)" run "$(or $(SCENARIO),soak)" "$(or $(VARIANT),base)"

lab6-ramp:
	@bash "$(LAB6_SCRIPT)" matrix ramp

lab6-stress:
	@bash "$(LAB6_SCRIPT)" matrix stress

lab6-soak:
	@bash "$(LAB6_SCRIPT)" matrix soak

lab6-all:
	@bash "$(LAB6_SCRIPT)" all

lab6-compare:
	@bash "$(LAB6_SCRIPT)" compare

lab6-dashboard:
	@python3 lab6/scripts/gen_dashboard.py

lab6-report-open:
	@xdg-open "$(CURDIR)/lab6/reports/comparison.html" >/dev/null 2>&1 || echo "Open $(CURDIR)/lab6/reports/comparison.html"
