"""Downloads an exact time range from the NVR with its "Download by Date" tab (the
by-file tab can only give whole ~1.5 hour segments).

    venv\Scripts\python -m scripts.nvr_download_range 2026-11-25 21:40:00 21:50:00

The NVR saves it in the background under %USERPROFILE%\PluginWeb\DownloadFiles\<today>.
"""
import re
import sys

from playwright.sync_api import sync_playwright

from backend.config import NVR_CHANNEL_LABEL, NVR_HEADLESS
from scripts.nvr_download import login, open_download_page, open_playback

day, start, end = sys.argv[1], sys.argv[2], sys.argv[3]
SET_VALUE = """(el, value) => {
    const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
    setter.call(el, value);
    for (const type of ['input', 'change', 'blur']) el.dispatchEvent(new Event(type, { bubbles: true }));
}"""

with sync_playwright() as pw:
    browser = pw.chromium.launch(headless=NVR_HEADLESS)
    page = browser.new_context(accept_downloads=True).new_page()
    page.on("dialog", lambda d: d.accept())
    try:
        login(page)
        open_playback(page)
        dl = open_download_page(page)
        dl.on("dialog", lambda d: d.accept())
        dl.get_by_text("Download by Date").first.click()
        dl.wait_for_timeout(1500)

        # Channel
        options = dl.eval_on_selector_all("select[ng-model*='szChannelId'] option", "els => els.map(e => [e.value, e.textContent])")
        value = next((v for v, text in options if NVR_CHANNEL_LABEL.lower() in text.lower()), None)
        if value is None:
            raise SystemExit(f"No channel matching {NVR_CHANNEL_LABEL!r}: {options}")
        dl.select_option("select[ng-model*='szChannelId']", value=value)

        # Slot 1: the wanted range, typed so the widget's own model updates.
        for model, text in (("oDateSlotTime.startTime1", f"{day} {start}"), ("oDateSlotTime.endTime1", f"{day} {end}")):
            sel = f"input[dp-model='{model}']"
            dl.eval_on_selector(sel, SET_VALUE, text)
            field = dl.locator(sel)
            field.click()
            field.press("Control+A")
            field.type(text, delay=30)
            field.press("Enter")
            dl.keyboard.press("Escape")
        dl.evaluate("document.querySelectorAll('.layui-laydate').forEach(e => e.remove())")

        # Typing only changes the box; this page's own model (what Download sends) stays at the
        # whole day unless it is set on the Angular scope.
        set_model = """(vals) => {
            const el = document.querySelector("input[dp-model='oDateSlotTime.startTime1']");
            const scope = window.angular.element(el).scope();
            const o = scope.oDateSlotTime || scope.$parent.oDateSlotTime;
            scope.$apply(() => { o.startTime1 = vals[0]; o.endTime1 = vals[1]; });
            return [o.startTime1, o.endTime1];
        }"""
        model = dl.evaluate(set_model, [f"{day} {start}", f"{day} {end}"])
        print("page model:", model)
        if model != [f"{day} {start}", f"{day} {end}"]:
            raise SystemExit("The NVR page did not take the time range - refusing to download")

        # Only slot 1 ticked.
        boxes = dl.locator("input[type=checkbox]:visible")
        for i in range(boxes.count()):
            box = boxes.nth(i)
            slot_input = box.locator("xpath=following::input[contains(@dp-model,'startTime')][1]")
            model = slot_input.get_attribute("dp-model") or ""
            if model.endswith("1"):
                box.check(force=True)
            elif "oDateSlotTime" in model:
                box.uncheck(force=True)

        states = []
        for i in range(boxes.count()):
            model = boxes.nth(i).locator("xpath=following::input[contains(@dp-model,'startTime')][1]").get_attribute("dp-model") or ""
            states.append((model.split(".")[-1], boxes.nth(i).is_checked()))
        print("slot checkboxes:", states)
        if any(checked for name, checked in states if name != "startTime1" and name.startswith("startTime")):
            raise SystemExit("A slot other than 1 is still ticked - refusing to download")
        for model in ("startTime1", "endTime1", "startTime2"):
            print(model, "=", dl.input_value(f"input[dp-model='oDateSlotTime.{model}']"))
        if "--dry" in sys.argv:
            raise SystemExit("dry run: nothing downloaded")
        # The visible "Download" button of this tab (not "Stop Downloading", not the by-file tab's).
        dl.locator("button:visible").filter(has_text=re.compile(r"^\W*Download\s*$")).first.click(force=True)
        print("Download requested for", day, start, "-", end)
        dl.wait_for_timeout(15000)
    finally:
        browser.close()
