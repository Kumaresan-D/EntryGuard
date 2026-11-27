"""Celery application shared by the FastAPI process (producer) and the worker (consumer)."""

from celery import Celery
from celery.signals import after_setup_logger, after_setup_task_logger

from backend.config import (
    CELERY_BROKER_DIR,
    CELERY_BROKER_URL,
    CELERY_RESULT_BACKEND,
    CELERY_RESULTS_DIR,
    CELERY_USES_FILESYSTEM,
)
from backend.logging_setup import add_file_handler

if CELERY_USES_FILESYSTEM:
    for _dir in (CELERY_BROKER_DIR, CELERY_RESULTS_DIR):
        _dir.mkdir(parents=True, exist_ok=True)

celery_app = Celery(
    "entryguard",
    broker=CELERY_BROKER_URL,
    backend=CELERY_RESULT_BACKEND,
    include=["backend.worker.tasks", "backend.worker.nvr_tasks"],
)

celery_app.conf.task_track_started = True
# Videos take minutes to hours: give each worker one task at a time, otherwise an
# idle worker sits empty while a busy one has the next videos reserved in its queue.
celery_app.conf.worker_prefetch_multiplier = 1
if CELERY_USES_FILESYSTEM:
    celery_app.conf.broker_transport_options = {
        "data_folder_in": str(CELERY_BROKER_DIR),
        "data_folder_out": str(CELERY_BROKER_DIR),
        "control_folder": str(CELERY_BROKER_DIR / "control"),
    }
else:
    # Hours-long video tasks: without this Redis re-delivers a task to a second
    # worker once the default 1h visibility timeout passes. Ack after finishing
    # so a crashed worker's video is retried instead of lost.
    celery_app.conf.broker_transport_options = {"visibility_timeout": 12 * 60 * 60}
    celery_app.conf.task_acks_late = True
    celery_app.conf.result_expires = 7 * 24 * 60 * 60


@after_setup_logger.connect
@after_setup_task_logger.connect
def _log_to_file(logger, **_kwargs):
    """Celery replaces the root logger config at startup; add our file handler after it."""
    add_file_handler(logger)
