"""Business logic for finding what got processed for a given NVR download date.

Reads the upload_log.json manifest (filename -> job_id) that both
scripts/upload_downloaded_videos.py and worker/nvr_tasks.py's
collect_and_upload_task write into each date's download folder, then looks
up each job's saved violation screenshots directly on disk - this works even
after a job's Celery result has expired, since it doesn't depend on Celery
at all, only on files already written to VIOLATIONS_DIR.
"""

import json
from datetime import datetime, timedelta

from backend.config import NVR_UPLOAD_LOG_FILENAME
from backend.services.minio_service import list_violation_indexes
from backend.storage import find_violation_screenshots, nvr_videos_folder_for
from backend.config import NGROK_DOMAIN, VIDEO_TIME_OFFSET_SECONDS


class DateNotFoundError(ValueError):
    """Raised when there's no upload_log.json for the requested date - the route layer maps this to a 404."""


def get_violation_images_for_date(date_str: str) -> list[dict]:
    """Returns one entry per violation screenshot from jobs created for
    date_str's download folder: {image, url, source_video, job_id, index}.

    url/index are what GET /jobs/{job_id}/violations/{index}/screenshot
    expects - that endpoint serves the actual JPEG bytes, this one is the
    index of what exists. source_video is the NVR video the screenshot was
    captured from, kept so a violation can be traced back to its footage.
    """
    manifest_path = nvr_videos_folder_for(date_str) / NVR_UPLOAD_LOG_FILENAME
    if not manifest_path.is_file():
        raise DateNotFoundError(f"No upload log found for {date_str} at {manifest_path}")

    job_ids_by_filename = json.loads(manifest_path.read_text())

    images = []
    for filename, job_id in job_ids_by_filename.items():
        
        minio_indexes = set(list_violation_indexes(job_id))
        for index in _violation_indexes(job_id, minio_indexes):
           
            local_image_url = f"/jobs/{job_id}/violations/{index}/screenshot"

            if NGROK_DOMAIN:
                local_image_url = f"{NGROK_DOMAIN}{local_image_url}"

            url = local_image_url
            images.append(
                {
                    "image": f"{job_id}_{index}.jpg",
                    "url": url,
                    "source_video": filename,
                    "job_id": job_id,
                    "index": index,
                }
            )
    return images


def _violation_indexes(job_id: str, minio_indexes: set[int]) -> list[int]:
    """Violation indexes for a job: whatever MinIO listed, so this keeps
    working once screenshots live only in the object store, falling back to
    VIOLATIONS_DIR when MinIO is disabled, unreachable, or has nothing yet."""
    if minio_indexes:
        return sorted(minio_indexes)
    return [int(path.stem.rsplit("_", 1)[-1]) for path in find_violation_screenshots(job_id)]


def _image_url(path: str) -> str:
    return f"{NGROK_DOMAIN.rstrip('/')}{path}" if NGROK_DOMAIN else path


def _clock(video_start: str | None, seconds: float) -> str | None:
    if not video_start:
        return None
    return (datetime.fromisoformat(video_start) + timedelta(seconds=VIDEO_TIME_OFFSET_SECONDS + seconds)).isoformat()


def get_violation_report(date_str: str) -> dict:
    """Final violations (screenshot URL + reason) for the videos recorded on date_str
    (the NVR's video date, i.e. the day *before* the processing run). Only real
    violations are returned - passages cleared by a matching check-in/out are not."""
    from backend.services.job_service import get_job_status

    manifest_path = nvr_videos_folder_for(date_str) / NVR_UPLOAD_LOG_FILENAME
    if not manifest_path.is_file():
        raise DateNotFoundError(f"No videos processed for {date_str}")

    items, pending = [], 0
    for filename, job_id in json.loads(manifest_path.read_text()).items():
        job = get_job_status(job_id)
        if job.get("status") != "SUCCESS":
            pending += 1
            continue
        if job.get("attendance") == "pending":
            pending += 1  # video-only verdict; check-in/out matching still running
            continue
        start = job.get("video_start")
        for position, v in enumerate(job.get("violations", [])):
            shot = v.get("screenshot_index")
            if shot is None and v.get("passage_index") is None:
                shot = position  # older results: screenshots are numbered in violation order
            if shot is not None:
                path = f"/jobs/{job_id}/violations/{shot}/screenshot"
            elif v.get("passage_index") is not None:
                path = f"/jobs/{job_id}/passages/{v['passage_index']}/screenshot"
            else:
                continue
            items.append(
                {
                    "type": "tailgating",
                    "date": date_str,
                    "time": _clock(start, v.get("start_time") or 0),
                    "status": v.get("status", "possible_tailgating"),
                    "reason": v.get("reason") or "More than one person passed on a single swipe",
                    "people": v.get("person_count"),
                    "image_url": _image_url(path),
                    "source_video": filename,
                    "job_id": job_id,
                }
            )
        for e in job.get("restricted_entries", []):
            if not e.get("has_screenshot"):
                continue
            items.append(
                {
                    "type": "restricted_area",
                    "date": date_str,
                    "time": _clock(start, e["time"]),
                    "status": "possible_violation",
                    "reason": "Person #%s crossed the restricted area (glass door) with no check-in/out nearby" % e["track_id"],
                    "people": 1,
                    "image_url": _image_url(f"/jobs/{job_id}/restricted/{e['screenshot_index']}/screenshot"),
                    "source_video": filename,
                    "job_id": job_id,
                }
            )
    items.sort(key=lambda i: i["time"] or "")
    return {"date": date_str, "count": len(items), "pending_jobs": pending, "violations": items}
