"""Dry run: what does the NVR's by-date tab's Angular model hold after we type the times?"""
import sys

from playwright.sync_api import sync_playwright

from backend.config import NVR_HEADLESS
from scripts.nvr_download import login, open_download_page, open_playback

with sync_playwright() as pw:
    browser = pw.chromium.launch(headless=NVR_HEADLESS)
    page = browser.new_context().new_page()
    page.on("dialog", lambda d: d.accept())
    try:
        login(page)
        open_playback(page)
        dl = open_download_page(page)
        dl.get_by_text("Download by Date").first.click()
        dl.wait_for_timeout(1500)
        probe = """() => {
            const el = document.querySelector("input[dp-model='oDateSlotTime.startTime1']");
            if (!window.angular) return 'no angular';
            const scope = window.angular.element(el).scope();
            const o = scope && (scope.oDateSlotTime || (scope.$parent && scope.$parent.oDateSlotTime));
            return o ? JSON.stringify(o) : 'no oDateSlotTime on scope';
        }"""
        print("model before:", dl.evaluate(probe)[:300])
        sel = "input[dp-model='oDateSlotTime.startTime1']"
        field = dl.locator(sel)
        field.click(); field.press("Control+A"); field.type("2026-11-25 21:40:00", delay=30); field.press("Enter")
        dl.wait_for_timeout(500)
        print("input value :", dl.input_value(sel))
        print("model after typing:", dl.evaluate(probe)[:120])
        dl.evaluate("""(vals) => {
            const el = document.querySelector("input[dp-model='oDateSlotTime.startTime1']");
            const scope = window.angular.element(el).scope();
            const o = scope.oDateSlotTime || scope.$parent.oDateSlotTime;
            scope.$apply(() => { o.startTime1 = vals[0]; o.endTime1 = vals[1]; });
        }""", ["2026-11-25 21:40:00", "2026-11-25 21:50:00"])
        print("model after $apply:", dl.evaluate(probe)[:300])
    finally:
        browser.close()
