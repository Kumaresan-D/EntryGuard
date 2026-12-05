"""Phase 1 of the NVR video pipeline: logs into the NVR's web UI and starts
downloading the previous day's recordings for one channel to this PC via the
NVR's own "Download to PC" mechanism.

This only *triggers* the download - the NVR then saves files locally in the
background under a folder such as C:\\Users\\<you>\\<date>, which can take
hours. Run scripts/upload_downloaded_videos.py afterwards, once those files exist.

    venv\\Scripts\\python -m scripts.nvr_download

Credentials/URL come from environment variables via .env (see .env.example)
- never hardcode them here.

NOTE: this was written without network access to the NVR to test against,
so two things are best-effort and likely to need adjustment on a first run:
  - login(): the login form's markup wasn't available, so its selectors are
    placeholders.
  - set_search_date_range(): the date fields are a 3rd-party picker widget
    (Wdate/laydate) bound through a custom Angular directive rather than a
    plain input, so setting .value directly may not "take."
Runs headless by default (config.NVR_HEADLESS) so it works unattended via
Task Scheduler (see scripts/setup_scheduled_tasks.ps1) - set NVR_HEADLESS=false
in .env while debugging so you can watch it; if a step fails, use
`playwright codegen <NVR_URL>` to record the working selector and swap it
into the corresponding function below.
"""

import os
import time
from datetime import date, timedelta
from pathlib import Path

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError, sync_playwright

from backend.config import (
    NVR_CHANNEL_LABEL,
    NVR_DOWNLOAD_IDLE_SECONDS,
    NVR_DOWNLOAD_MAX_WAIT_MINUTES,
    NVR_DOWNLOAD_SOURCE_DIR,
    NVR_HEADLESS,
    NVR_PASSWORD,
    NVR_ROWS_TO_DOWNLOAD,
    NVR_URL,
    NVR_USERNAME,
)
from backend.storage import nvr_videos_folder_for

# After clicking "Download to PC", how long to keep the browser open waiting
# for the NVR to hand the browser a file. Closing it right away would cancel a
# browser-driven download before it starts.
DOWNLOAD_START_WAIT_SECONDS = 60


def target_date() -> str:
    # NVR_TARGET_DATE=YYYY-MM-DD downloads that day instead of yesterday (needs the NVR to still hold it).
    override = os.environ.get("NVR_TARGET_DATE", "").strip()
    return override or (date.today() - timedelta(days=1)).strftime("%Y-%m-%d")


def login(page: Page) -> None:
    page.goto(NVR_URL, wait_until="networkidle")
    # TODO: adjust to the NVR's actual login form - these are placeholders,
    # since that page's markup wasn't available while writing this script.
    page.fill("#username", NVR_USERNAME)
    page.fill("#password", NVR_PASSWORD)
    page.click("button.login-btn")
    page.wait_for_load_state("networkidle")


def open_playback(page: Page) -> None:
    page.click("#nav a:has-text('Playback')")
    page.wait_for_load_state("networkidle")


def open_download_page(page: Page) -> Page:
    """Clicks the Download button and returns whichever page the download UI
    ends up on. Some of these NVR UIs open it in a new tab/window (a popup)
    rather than navigating the current tab, so this tries that first and
    falls back to same-page navigation if no popup appears."""
    try:
        with page.expect_popup(timeout=5000) as popup_info:
            page.click("button[title='Download']")
        download_page = popup_info.value
    except PlaywrightTimeoutError:
        download_page = page
    download_page.wait_for_load_state("networkidle")
    return download_page


def select_channel(page: Page, label_substring: str) -> None:
    """Selects the <option> in #channelLink whose text contains label_substring
    (options are labeled like "[A8] North West", so this matches a substring
    rather than requiring the exact bracketed text)."""
    value = page.eval_on_selector_all(
        "#channelLink option",
        """(options, label) => {
            const match = options.find(o => o.textContent.includes(label));
            return match ? match.value : null;
        }""",
        label_substring,
    )
    if value is None:
        raise RuntimeError(f"No channel option matching {label_substring!r} found")
    page.select_option("#channelLink", value=value)


def set_search_date_range(page: Page, day: str) -> None:
    """Sets both the start and end date fields to the same day (a single
    full day's search window). See the module docstring's caveat about this
    being a best-effort approach against a 3rd-party date-picker widget."""
    # NVR_START_TIME / NVR_END_TIME ("HH:MM:SS") narrow the window within the day.
    times = {
        "oSearchTime.startTime": os.environ.get("NVR_START_TIME", "").strip(),
        "oSearchTime.endTime": os.environ.get("NVR_END_TIME", "").strip(),
    }
    for dp_model in ("oSearchTime.startTime", "oSearchTime.endTime"):
        value = f"{day} {times[dp_model]}" if times[dp_model] else day
        page.eval_on_selector(
            f"input[dp-model='{dp_model}']",
            """(el, value) => {
                const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
                setter.call(el, value);
                el.dispatchEvent(new Event('input', { bubbles: true }));
                el.dispatchEvent(new Event('change', { bubbles: true }));
                el.dispatchEvent(new Event('blur', { bubbles: true }));
            }""",
            value,
        )
        # The widget's own model only updates on real keyboard input, so type it too.
        field = page.locator(f"input[dp-model='{dp_model}']")
        field.click(force=True)
        field.press("Control+A")
        field.type(value, delay=30)
        field.press("Enter")
        # Do NOT press the picker's OK/Confirm button: it commits the picker's own highlighted
        # day (today), overwriting the typed date - that downloaded the wrong day.
        page.keyboard.press("Escape")
        # The picker popup stays open and covers the next field (it blocked the end-date click
        # with "<th>Tu</th> intercepts pointer events"), so remove it before moving on.
        page.evaluate("document.querySelectorAll('.layui-laydate').forEach(e => e.remove())")
    page.wait_for_timeout(500)
    # Close any date-picker popup so it cannot cover the Search button.
    page.evaluate("document.querySelectorAll('.layui-laydate').forEach(e => e.remove())")
    shown = {m: page.input_value(f"input[dp-model='{m}']") for m in times}
    print(f"Search dates set to: {shown}")
    if any(day not in v for v in shown.values()):
        # Put the wanted date back (no clicks, so the picker cannot change it) and check again.
        for m in times:
            page.eval_on_selector(
                f"input[dp-model='{m}']",
                """(el, value) => {
                    const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
                    setter.call(el, value);
                    el.dispatchEvent(new Event('input', { bubbles: true }));
                    el.dispatchEvent(new Event('change', { bubbles: true }));
                }""",
                f"{day} {times[m]}" if times[m] else day,
            )
        shown = {m: page.input_value(f"input[dp-model='{m}']") for m in times}
        print(f"Search dates after correction: {shown}")
        if any(day not in v for v in shown.values()):
            # Never download a different day's footage than the one the check-ins were synced for.
            raise RuntimeError(f"The NVR date fields show {shown}, not {day}; aborting instead of downloading the wrong day.")

def search(page: Page) -> None:
    page.click("button.search-btn")
    page.wait_for_selector(".table-body .table-row")
    rows = page.locator(".table-body .table-row:visible")
    for i in range(min(2, rows.count())):
        print(f"Result row {i + 1}: {' '.join(rows.nth(i).inner_text().split())}")


def select_top_rows(page: Page, count: int) -> None:
    """Only selects rows that are actually visible: this table keeps a fixed
    number of row "slots" in the DOM regardless of how many results a search
    returns, and any unused slots stay hidden (not removed) - so counting
    all .checkbox elements overcounts when a search returns few results."""
    checkboxes = page.locator(".table-body .table-row .checkbox:visible")
    available = checkboxes.count()
    if available < count:
        print(f"Only {available} row(s) available (wanted {count}) - selecting all of them.")
    for i in range(min(count, available)):
        checkboxes.nth(i).check(force=True)


def start_download(page: Page) -> None:
    button = page.locator("button:has-text('Download to PC')")
    button.scroll_into_view_if_needed()
    button.click(force=True)


def wait_for_plugin_download(day: str) -> bool:
    """Keeps the browser open while the NVR's plugin saves the files. Closing the page cancels
    that download, so wait until a video exists, no .part file is left and nothing has grown for
    NVR_DOWNLOAD_IDLE_SECONDS - or NVR_DOWNLOAD_MAX_WAIT_MINUTES pass. Returns True when finished."""
    folders = {Path(NVR_DOWNLOAD_SOURCE_DIR) / day, nvr_videos_folder_for(day)}

    def snapshot() -> dict:
        files = {}
        for folder in folders:
            if folder.is_dir():
                for path in folder.iterdir():
                    if path.is_file() and path.suffix.lower() not in (".json",):
                        files[str(path)] = path.stat().st_size
        return files

    deadline = time.time() + NVR_DOWNLOAD_MAX_WAIT_MINUTES * 60
    last, last_change = snapshot(), time.time()
    print(f"Waiting for the NVR plugin to save files into {', '.join(map(str, folders))} ...")
    while time.time() < deadline:
        time.sleep(10)
        now = snapshot()
        if now != last:
            last, last_change = now, time.time()
            print(f"  {len(now)} file(s), {sum(now.values()) / 1e6:.0f} MB so far")
            continue
        has_video = any(not name.lower().endswith(".part") for name in now)
        has_part = any(name.lower().endswith(".part") for name in now)
        idle = time.time() - last_change
        if has_video and not has_part and idle >= NVR_DOWNLOAD_IDLE_SECONDS:
            print(f"Download finished: {len(now)} file(s).")
            return True
        if not now and idle >= 180:
            print("No file appeared after 3 minutes - the NVR did not start saving.")
            return False
    print(f"Gave up waiting after {NVR_DOWNLOAD_MAX_WAIT_MINUTES} minutes; the download may still be partial.")
    return False


def main() -> bool:
    """Returns True when the files were fully saved before the browser closed."""
    if not (NVR_URL and NVR_USERNAME and NVR_PASSWORD):
        raise SystemExit("Set NVR_URL, NVR_USERNAME, and NVR_PASSWORD in .env before running this.")

    day = target_date()
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=NVR_HEADLESS)
        context = browser.new_context(accept_downloads=True)
        downloads = []
        # "download" is a page-level event, so hook the main page and any popup tab
        # (the download UI may open in one).
        context.on("page", lambda p: p.on("download", lambda d: downloads.append(d)))
        page = context.new_page()
        page.on("dialog", lambda dialog: dialog.accept())  # auto-accept any "start download?" confirm popups
        try:
            login(page)
            open_playback(page)
            download_page = open_download_page(page)
            download_page.on("dialog", lambda dialog: dialog.accept())
            select_channel(download_page, NVR_CHANNEL_LABEL)
            set_search_date_range(download_page, day)
            search(download_page)
            select_top_rows(download_page, NVR_ROWS_TO_DOWNLOAD)
            start_download(download_page)
            download_page.wait_for_timeout(DOWNLOAD_START_WAIT_SECONDS * 1000)

            if downloads:
                folder = nvr_videos_folder_for(day)
                folder.mkdir(parents=True, exist_ok=True)
                for download in downloads:
                    target = folder / download.suggested_filename
                    print(f"Saving {download.suggested_filename} ...")
                    download.save_as(target)  # blocks until the file is fully received
                    print(f"  -> {target}")
                print(f"Saved {len(downloads)} file(s) to {folder} - run scripts.upload_downloaded_videos next.")
                return True
            else:
                print(
                    f"Clicked 'Download to PC' for {day}, but the browser received no file within "
                    f"{DOWNLOAD_START_WAIT_SECONDS}s. The NVR may save via its own plugin/client instead "
                    f"(expect files under your user profile, several hours) - check your user profile folder for a '{day}' folder; "
                    f"if nothing appears, run with NVR_HEADLESS=false and watch what the page does after the click."
                )
                # The plugin downloads only while this page is open: do not close the browser yet.
                return wait_for_plugin_download(day)
        finally:
            browser.close()


if __name__ == "__main__":
    main()
