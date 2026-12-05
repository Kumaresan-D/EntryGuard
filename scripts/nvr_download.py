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
    """Sets both date fields to `day` by picking it in the calendar popup.

    Typing a date into the field changes only what the box shows - the page keeps searching
    today (verified against the NVR: fields showing 2026-12-03 still returned 2026-12-05
    recordings). The date only counts once the day is clicked in the calendar and OK pressed.
    The time of day keeps the picker's default (00:00:00 start, 23:59:59 end = the whole day).
    """
    year, month, dom = (int(v) for v in day.split("-"))
    for dp_model in ("oSearchTime.startTime", "oSearchTime.endTime"):
        selector = f"input[dp-model='{dp_model}']"
        page.evaluate("document.querySelectorAll('.layui-laydate').forEach(e => e.remove())")
        page.locator(selector).click()
        popup = page.locator(".layui-laydate").last
        popup.wait_for(state="visible", timeout=10000)
        # Page to the right month (the popup opens on the field's current month).
        for _ in range(36):
            shown = popup.locator(".laydate-set-ym span[lay-type='month']").first.get_attribute("lay-ym")
            shown_year, shown_month = (int(v) for v in shown.split("-"))
            if (shown_year, shown_month) == (year, month):
                break
            popup.locator(".laydate-prev-m" if (shown_year, shown_month) > (year, month) else ".laydate-next-m").click()
            page.wait_for_timeout(150)
        # Cells are labelled without zero padding: lay-ymd="2026-12-3".
        popup.locator(f"td[lay-ymd='{year}-{month}-{dom}']").click()
        popup.locator(".laydate-btns-confirm").click()
        page.wait_for_timeout(300)
    page.evaluate("document.querySelectorAll('.layui-laydate').forEach(e => e.remove())")
    shown = {m: page.input_value(f"input[dp-model='{m}']") for m in ("oSearchTime.startTime", "oSearchTime.endTime")}
    print(f"Search dates set to: {shown}")
    if any(not v.startswith(day) for v in shown.values()):
        # Never download a different day's footage than the one the check-ins were synced for.
        raise RuntimeError(f"The NVR date fields show {shown}, not {day}; aborting instead of downloading the wrong day.")
    if os.environ.get("NVR_START_TIME") or os.environ.get("NVR_END_TIME"):
        print("NOTE: NVR_START_TIME / NVR_END_TIME are not applied - the calendar keeps the whole day (00:00:00-23:59:59).")


def search(page: Page, day: str | None = None) -> None:
    page.click("button.search-btn")
    page.wait_for_selector(".table-body .table-row")
    rows = page.locator(".table-body .table-row:visible")
    texts = [" ".join(rows.nth(i).inner_text().split()) for i in range(rows.count())]
    for i, text in enumerate(texts[:3]):
        print(f"Result row {i + 1}: {text}")
    if day and texts and not any(day in text for text in texts):
        raise RuntimeError(f"None of the {len(texts)} search results is from {day}; aborting instead of downloading the wrong day.")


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
            search(download_page, day)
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
