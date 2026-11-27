"""In-process APScheduler that triggers the NVR pipeline every night.

The job does exactly what POST /nvr/download does: enqueue
run_nvr_download_task, which downloads "yesterday" (at 00:00 on the 19th that
is the whole of the 18th) and then schedules collect_and_upload_task
NVR_UPLOAD_DELAY_SECONDS later. The pipeline itself is unchanged - this only
adds the trigger. Started/stopped from backend/main.py's lifespan, so it runs
only while the API process is up.
"""

import logging

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from backend.config import (
    ATTENDANCE_API_URL,
    ATTENDANCE_ENABLED,
    ATTENDANCE_SYNC_MINUTES,
    NVR_SCHEDULE_HOUR,
    NVR_SCHEDULE_MINUTE,
    NVR_VIDEO_RETENTION_DAYS,
)
from backend.services.attendance_service import sync_from_api
from backend.storage import purge_old_nvr_videos
from backend.worker.nvr_tasks import VIDEO_EXTENSIONS, run_nvr_download_task

logger = logging.getLogger(__name__)

_scheduler = BackgroundScheduler()


def _trigger_nvr_download() -> None:
    result = run_nvr_download_task.apply_async()
    logger.info("Scheduled NVR download enqueued (task_id=%s)", result.id)


def _purge_old_videos() -> None:
    deleted = purge_old_nvr_videos(NVR_VIDEO_RETENTION_DAYS, VIDEO_EXTENSIONS)
    logger.info("Retention cleanup (%d days): deleted %d video(s)", NVR_VIDEO_RETENTION_DAYS, len(deleted))


def _sync_attendance() -> None:
    try:
        sync_from_api()
    except Exception:  # one failed pull must not stop the schedule
        logger.exception("Attendance sync failed")


def start_scheduler() -> None:
    if ATTENDANCE_ENABLED and ATTENDANCE_API_URL:
        _scheduler.add_job(
            _sync_attendance,
            IntervalTrigger(minutes=ATTENDANCE_SYNC_MINUTES),
            id="attendance_sync",
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )
    _scheduler.add_job(
        _purge_old_videos,
        CronTrigger(hour=3, minute=0),  # well clear of the 00:00 download and its processing
        id="purge_old_videos",
        replace_existing=True,
        coalesce=True,
        misfire_grace_time=60 * 60,
    )
    _scheduler.add_job(
        _trigger_nvr_download,
        CronTrigger(hour=NVR_SCHEDULE_HOUR, minute=NVR_SCHEDULE_MINUTE),
        id="nvr_download",
        replace_existing=True,
        coalesce=True,  # collapse runs missed while the API was down into one
        misfire_grace_time=60 * 60,  # still fire if the API comes up within an hour of the slot
    )
    _scheduler.start()


def shutdown_scheduler() -> None:
    if _scheduler.running:
        _scheduler.shutdown(wait=False)
