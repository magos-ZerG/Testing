#!/usr/bin/env python3
"""Скриншот дашборда Grafana для отчёта (запускается в контейнере, см. shot.sh).

usage: screenshot.py <grafana_url> <testid> <from_ms> <to_ms> <out.png> [height]
"""
import os
import sys

from playwright.sync_api import sync_playwright

base, testid, frm, to, out = sys.argv[1:6]
height = int(sys.argv[6]) if len(sys.argv) > 6 else 6200
url = f"{base}/d/lab4-studymate?var-testid={testid}&from={frm}&to={to}&kiosk&theme=light"

with sync_playwright() as p:
    browser = p.chromium.launch()
    # Grafana 12 прокручивает внутренний контейнер, поэтому сразу берём высокий viewport —
    # тогда все панели видимы и отрисовываются без прокрутки.
    page = browser.new_page(viewport={"width": 1700, "height": height}, locale="ru-RU",
                            timezone_id=os.environ.get("SHOT_TZ") or "UTC")
    page.goto(url, wait_until="networkidle", timeout=120_000)
    page.wait_for_timeout(8000)
    page.wait_for_load_state("networkidle")
    page.screenshot(path=out, full_page=True)
    browser.close()
print(f"screenshot: {out}")
