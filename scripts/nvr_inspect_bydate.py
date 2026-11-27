"""Prints the controls on the NVR's "Download by Date" tab (no download)."""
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
        for el in dl.locator("input:visible, select:visible, button:visible, .tab:visible").all():
            attrs = el.evaluate("e => [e.tagName, e.type||'', e.className||'', e.getAttribute('dp-model')||e.getAttribute('ng-model')||'', e.value||e.innerText||''].join(' | ')")
            print(attrs[:160])
    finally:
        browser.close()
