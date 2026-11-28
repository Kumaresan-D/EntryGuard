"""Downloads NVR recordings for a time window straight over the NVR's ISAPI
HTTP API (digest auth) - no browser and no web plugin, unlike
scripts/nvr_download.py, whose "Download to PC" needs the vendor's local helper.

    venv\\Scripts\\python -m scripts.nvr_isapi_download --date 2026-10-22 --start 10:00 --end 11:30

Searches the NVR for recording segments overlapping the window and saves each
one to NVR_VIDEOS_DIR/<date>/, the folder scripts/upload_downloaded_videos.py
reads from. Segments are whole files (~1.5h each on this NVR), so the saved
video can extend a bit past the requested window.

The NVR reports segment times in its own local time (labelled "Z"), so
--start/--end are NVR local time too.

NVR_TRACK_ID is the channel's track id (channel number * 100 + 1; the "[A8]
North West" camera is 801).
"""

import argparse
import html
import re
from datetime import date

import requests
from requests.auth import HTTPDigestAuth

from backend.config import NVR_PASSWORD, NVR_URL, NVR_USERNAME
from backend.storage import nvr_videos_folder_for

DEFAULT_TRACK_ID = 801
CHUNK_SIZE_BYTES = 1024 * 1024
TIMEOUT_SECONDS = 60


def find_segments(auth: HTTPDigestAuth, track_id: int, day: str, start: str, end: str) -> list[dict]:
    body = f"""<?xml version="1.0" encoding="utf-8"?>
<CMSearchDescription>
<searchID>C1B7B3C2-0000-0000-0000-000000000003</searchID>
<trackIDList><trackID>{track_id}</trackID></trackIDList>
<timeSpanList><timeSpan><startTime>{day}T{start}:00Z</startTime><endTime>{day}T{end}:00Z</endTime></timeSpan></timeSpanList>
<maxResults>50</maxResults><searchResultPostion>0</searchResultPostion>
<metadataList><metadataDescriptor>//recordType.meta.std-cgi.com</metadataDescriptor></metadataList>
</CMSearchDescription>"""
    response = requests.post(
        f"{NVR_URL}/ISAPI/ContentMgmt/search",
        data=body,
        auth=auth,
        headers={"Content-Type": "application/xml"},
        timeout=TIMEOUT_SECONDS,
    )
    response.raise_for_status()

    segments = []
    for item in re.findall(r"<searchMatchItem>.*?</searchMatchItem>", response.text, re.S):
        uri = html.unescape(re.search(r"<playbackURI>(.*?)</playbackURI>", item).group(1))
        segments.append(
            {
                "start": re.search(r"<startTime>(.*?)</startTime>", item).group(1),
                "end": re.search(r"<endTime>(.*?)</endTime>", item).group(1),
                "uri": uri,
            }
        )
    return segments


def download_segment(auth: HTTPDigestAuth, segment: dict, target) -> None:
    request_body = (
        '<?xml version="1.0" encoding="utf-8"?>'
        '<downloadRequest version="1.0" xmlns="http://www.isapi.org/ver20/XMLSchema">'
        f"<playbackURI>{html.escape(segment['uri'])}</playbackURI></downloadRequest>"
    )
    partial = target.with_suffix(target.suffix + ".part")  # never leave a half file that looks finished
    with requests.post(
        f"{NVR_URL}/ISAPI/ContentMgmt/download",
        data=request_body,
        auth=auth,
        headers={"Content-Type": "application/xml"},
        stream=True,
        timeout=TIMEOUT_SECONDS,
    ) as response:
        response.raise_for_status()
        total = int(response.headers.get("Content-Length", 0))
        received = 0
        next_report = 0
        with partial.open("wb") as out:
            for chunk in response.iter_content(CHUNK_SIZE_BYTES):
                out.write(chunk)
                received += len(chunk)
                if received >= next_report:
                    print(f"  {received / 1024 / 1024:,.0f} / {total / 1024 / 1024:,.0f} MB", flush=True)
                    next_report += 100 * 1024 * 1024
    partial.replace(target)


def main() -> None:
    if not (NVR_URL and NVR_USERNAME and NVR_PASSWORD):
        raise SystemExit("Set NVR_URL, NVR_USERNAME, and NVR_PASSWORD in .env before running this.")

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--date", default=date.today().strftime("%Y-%m-%d"), help="YYYY-MM-DD (default: today)")
    parser.add_argument("--start", default="00:00", help="HH:MM window start, NVR local time")
    parser.add_argument("--end", default="23:59", help="HH:MM window end, NVR local time")
    parser.add_argument("--track-id", type=int, default=DEFAULT_TRACK_ID)
    args = parser.parse_args()

    auth = HTTPDigestAuth(NVR_USERNAME, NVR_PASSWORD)
    segments = find_segments(auth, args.track_id, args.date, args.start, args.end)
    if not segments:
        raise SystemExit(f"No recordings found on track {args.track_id} for {args.date} {args.start}-{args.end}.")

    folder = nvr_videos_folder_for(args.date)
    folder.mkdir(parents=True, exist_ok=True)

    for segment in segments:
        stamp = re.sub(r"[^0-9T]", "", segment["start"])
        target = folder / f"ch{args.track_id}_{stamp}.mp4"
        print(f"{segment['start']} -> {segment['end']}  =>  {target}")
        download_segment(auth, segment, target)
    print(f"Saved {len(segments)} file(s) to {folder}")


if __name__ == "__main__":
    main()
