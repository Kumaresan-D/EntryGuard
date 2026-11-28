"""Dry run of the NVR search: sets the date/time window, searches, prints the date
fields and the result rows. Downloads nothing.
    $env:NVR_TARGET_DATE="2026-11-24"; $env:NVR_START_TIME="12:00:00"; $env:NVR_END_TIME="15:00:00"
    venv\Scripts\python -m scripts.nvr_dry_run
"""
from playwright.sync_api import sync_playwright

from backend.config import NVR_CHANNEL_LABEL, NVR_HEADLESS, NVR_PASSWORD, NVR_URL, NVR_USERNAME
from scripts.nvr_download import login, open_download_page, open_playback, search, select_channel, set_search_date_range, target_date

with sync_playwright() as pw:
    browser = pw.chromium.launch(headless=NVR_HEADLESS)
    page = browser.new_context().new_page()
    page.on("dialog", lambda d: d.accept())
    try:
        login(page)
        open_playback(page)
        dl = open_download_page(page)
        dl.on("dialog", lambda d: d.accept())
        select_channel(dl, NVR_CHANNEL_LABEL)
        for m in ("oSearchTime.startTime", "oSearchTime.endTime"):
            print("before", m, "=", dl.input_value(f"input[dp-model='{m}']"))
        set_search_date_range(dl, target_date())
        for m in ("oSearchTime.startTime", "oSearchTime.endTime"):
            print("after ", m, "=", dl.input_value(f"input[dp-model='{m}']"))
        search(dl)
        for row in dl.locator(".table-body .table-row:visible").all():
            print(" | ".join(row.inner_text().split("\n")))
    finally:
        browser.close()
