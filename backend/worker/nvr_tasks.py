"""Celery tasks backing POST /nvr/download: trigger the NVR download, then
automatically collect and process whatever it saved locally after a delay.

Split into two tasks so the multi-hour wait for the NVR to finish saving
files doesn't tie up a worker slot - collect_and_upload_task is scheduled
with a countdown (Celery just delays when it becomes available on the
broker) rather than the trigger task sleeping.
"""

import json
import logging
import os
import subprocess
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from backend.celery_app import celery_app
from backend.config import (
    DEFAULT_CONFIDENCE_THRESHOLD,
    DEFAULT_EVENT_GAP_SECONDS,
    NVR_DOWNLOAD_MAX_WAIT_MINUTES,
    NVR_UPLOAD_LOG_FILENAME,
    NVR_WATCH_INTERVAL_SECONDS,
    NVR_ZONE,
)
from backend.core.video_time import parse_video_start
from backend.services.attendance_service import sync_checkins_for_date
from backend.storage import nvr_videos_folder_for, stage_nvr_downloads
from backend.worker.tasks import process_video_task

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DOWNLOAD_STATE_FILENAME = ".download_state"  # written by scripts/nvr_download.py

# .dav/.264 are common proprietary NVR export containers; core/video_processor.py's
# cv2.VideoCapture generally cannot open them directly - a resulting job
# failing immediately with "Could not open video" likely needs that file
# re-exported/converted to .mp4 first.
VIDEO_EXTENSIONS = {".mp4", ".avi", ".mov", ".mkv", ".dav", ".264"}


def _yesterday() -> str:
    return (date.today() - timedelta(days=1)).strftime("%Y-%m-%d")


@celery_app.task(name="run_nvr_download_task", bind=True)
def run_nvr_download_task(self):
    """Starts scripts/nvr_download.py's browser automation in its own process, then hands over to
    watch_and_process_task, which processes each video as soon as it is saved.

    Computes the target date once, here, and passes it through explicitly to
    collect_and_upload_task rather than having that task recompute "yesterday"
    at its own (much later) execution time - otherwise a download triggered
    late at night could have its collection step run past midnight and land
    on the wrong day's folder.
    """
    target_date = _yesterday()
    logger.info("NVR download started for %s", target_date)
    # Load that day's check-in/out records first, so they are in the database by the time the videos are judged.
    sync_checkins_for_date(target_date)

    # The browser must stay open while the NVR plugin saves files (hours), so it runs in its own
    # process: this worker stays free to process each video as soon as it has been saved.
    folder = nvr_videos_folder_for(target_date)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / DOWNLOAD_STATE_FILENAME).unlink(missing_ok=True)
    env = {**os.environ, "NVR_TARGET_DATE": target_date}
    subprocess.Popen([sys.executable, "-m", "scripts.nvr_download"], cwd=str(REPO_ROOT), env=env)

    watch_and_process_task.apply_async(args=[target_date, time.time()], countdown=NVR_WATCH_INTERVAL_SECONDS)
    logger.info("NVR download of %s running; watching for finished videos every %ss", target_date, NVR_WATCH_INTERVAL_SECONDS)


def _finished_videos(folder: Path, state: dict[str, int], download_over: bool) -> list[Path]:
    """Videos in folder that are completely saved: not .part and the same size as at the previous
    check (or everything, once the download has ended). state maps file name -> size seen last time."""
    done = []
    for path in sorted(folder.iterdir()):
        if path.suffix.lower() not in VIDEO_EXTENSIONS:
            continue
        size = path.stat().st_size
        if download_over or (size > 0 and state.get(path.name) == size):
            done.append(path)
        state[path.name] = size
    return done


@celery_app.task(name="watch_and_process_task", bind=True)
def watch_and_process_task(self, target_date: str, started_at: float, seen: dict | None = None, log: dict | None = None):
    """Runs every NVR_WATCH_INTERVAL_SECONDS while the NVR is saving target_date's videos: every video
    that is completely saved (and not yet queued) gets its own process_video_task right away, so
    detection starts with the first finished file instead of waiting for the whole day. Re-schedules
    itself until the download process has ended (one last pass then) or the maximum wait is over."""
    if not NVR_ZONE:
        raise RuntimeError("NVR_ZONE must be set in .env before videos can be processed.")

    folder, _ = stage_nvr_downloads(target_date, VIDEO_EXTENSIONS)
    seen = seen or {}
    log_path = folder / NVR_UPLOAD_LOG_FILENAME
    if log is None:
        log = json.loads(log_path.read_text()) if log_path.is_file() else {}

    state_file = folder / DOWNLOAD_STATE_FILENAME
    download_state = state_file.read_text().strip() if state_file.is_file() else "running"
    download_over = download_state != "running"
    timed_out = time.time() - started_at > (NVR_DOWNLOAD_MAX_WAIT_MINUTES + 30) * 60

    new = [p for p in _finished_videos(folder, seen, download_over or timed_out) if p.name not in log]
    for video_path in new:
        start = parse_video_start(video_path.name)
        log[video_path.name] = process_video_task.apply_async(
            args=[
                str(video_path),
                NVR_ZONE,
                DEFAULT_CONFIDENCE_THRESHOLD,
                DEFAULT_EVENT_GAP_SECONDS,
                start.isoformat() if start else None,
            ]
        ).id
    if new:
        log_path.write_text(json.dumps(log, indent=2))
    logger.info("NVR watch %s: queued %d new video(s), %d total (download: %s)", target_date, len(new), len(log), download_state)

    if download_over or timed_out:
        # Last segment runs past midnight: pull the next day's check-ins too, then stop watching.
        sync_checkins_for_date(target_date)
        sync_checkins_for_date((datetime.strptime(target_date, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d"))
        logger.info("NVR watch %s finished: %d video(s) queued", target_date, len(log))
        return {"folder": str(folder), "job_ids": list(log.values()), "download": download_state}

    watch_and_process_task.apply_async(args=[target_date, started_at, seen, log], countdown=NVR_WATCH_INTERVAL_SECONDS)
    return {"queued_now": len(new), "total": len(log)}


@celery_app.task(name="collect_and_upload_task", bind=True)
def collect_and_upload_task(self, target_date: str | None = None):
    """Scans target_date's download folder (default: yesterday) and enqueues
    a process_video_task per video file found - reuses each file's existing
    path on disk directly, no need to copy it into UPLOAD_DIR first since
    it's already local.

    Also writes NVR_UPLOAD_LOG_FILENAME into that same folder (filename ->
    job_id) - the same manifest format scripts/upload_downloaded_videos.py
    already writes - so GET /nvr/images/{date} can later look up which jobs
    (and therefore which violation screenshots) came from that date.
    """
    if not NVR_ZONE:
        raise RuntimeError("NVR_ZONE must be set in .env before videos can be processed.")

    target_date = target_date or _yesterday()
    # Pull again right before judging: swipes made after the download started (late punches) are included.
    sync_checkins_for_date(target_date)
    # The last segment of a day usually runs past midnight (e.g. until 00:22), so the next day's
    # first swipes belong to it too, and the first segment starts the night before (synced earlier).
    sync_checkins_for_date((datetime.strptime(target_date, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d"))
    folder, skipped = stage_nvr_downloads(target_date, VIDEO_EXTENSIONS)

    videos = sorted(p for p in folder.iterdir() if p.suffix.lower() in VIDEO_EXTENSIONS)
    logger.info("NVR collect %s: %d video(s) found, %d skipped", target_date, len(videos), len(skipped))
    if not videos:
        return {"folder": str(folder), "job_ids": [], "skipped": skipped, "error": "no videos found"}
    log = {}
    for video_path in videos:
        # The recording's start time (from its file name) lets the task line
        # video seconds up with the attendance log; None if the name has none.
        start = parse_video_start(video_path.name)
        log[video_path.name] = process_video_task.apply_async(
            args=[
                str(video_path),
                NVR_ZONE,
                DEFAULT_CONFIDENCE_THRESHOLD,
                DEFAULT_EVENT_GAP_SECONDS,
                start.isoformat() if start else None,
            ]
        ).id
    logger.info("NVR collect %s: queued %d job(s): %s", target_date, len(log), log)
    (folder / NVR_UPLOAD_LOG_FILENAME).write_text(json.dumps(log, indent=2))

    return {"folder": str(folder), "job_ids": list(log.values()), "skipped": skipped}
