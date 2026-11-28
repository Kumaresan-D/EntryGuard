"""Celery task: run turnstile tailgate detection over an uploaded video."""

import logging
import os
import time
from datetime import datetime, timedelta

import cv2

from backend.celery_app import celery_app
from backend.config import (
    AI_REVIEW,
    ATTENDANCE_ENABLED,
    DEFAULT_CONFIDENCE_THRESHOLD,
    DEFAULT_EVENT_GAP_SECONDS,
    PREVIEW_EVERY_N_ANALYSED_FRAMES,
    PREVIEW_MAX_WIDTH,
    SWIPE_WINDOW_AFTER_SECONDS,
    SWIPE_WINDOW_BEFORE_SECONDS,
    PUNCHER_CHECK,
    PUNCHER_MARGIN_PIXELS,
    RESTRICTED_ZONE,
    SCANNER_ROIS,
    VIDEO_TIME_OFFSET_SECONDS,
)
from backend.core.detector import PersonDetector
from backend.core.hand_interaction import build_hand_branch
from backend.core.ai_review import FrameBuffer, make_sheet, review as ai_review
from backend.core.passage_analysis import (
    candidate_indexes,
    count_statuses,
    judge_passages,
    observe_passages,
    reconcile,
    slim_passages,
    violations_from,
)
from backend.core.restricted_zone import RestrictedZoneMonitor
from backend.core.scanner_presence import ScannerPresence
from backend.core.tailgate_detector import TailgateDetector
from backend.core.tracker import PersonTracker
from backend.core.attendance_matching import check_restricted_entries
from backend.core.video_clock import read_video_start
from backend.core.video_processor import process_video_with_tailgate_detection
from backend.services.attendance_service import fetch_swipes
from backend.services.minio_service import delete_violation_screenshot, upload_violation_screenshot
from backend.storage import (
    passage_screenshot_path_for,
    passage_sheet_path_for,
    preview_path_for,
    restricted_screenshot_path_for,
    violation_screenshot_path_for,
)

logger = logging.getLogger(__name__)

_detector_cache = {}


def _get_detector(confidence_threshold: float) -> PersonDetector:
    if confidence_threshold not in _detector_cache:
        _detector_cache[confidence_threshold] = PersonDetector(confidence_threshold=confidence_threshold)
    return _detector_cache[confidence_threshold]


@celery_app.task(name="process_video_task", bind=True)
def process_video_task(
    self,
    input_path: str,
    zone: tuple,
    confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
    event_gap_seconds: float = DEFAULT_EVENT_GAP_SECONDS,
    video_start: str | None = None,
):
    """zone is (v1, v2, ..., vN): the vertices of the turnstile passage polygon.
    video_start is the recording's start time as an ISO string (from the NVR
    file name); without it attendance can't be matched to the video."""
    started_at = time.perf_counter()
    logger.info(
        "job %s: started - %s zone=%s confidence=%s event_gap=%ss video_start=%s",
        self.request.id, input_path, zone, confidence_threshold, event_gap_seconds, video_start,
    )
    detector = _get_detector(confidence_threshold)
    tracker = PersonTracker(detector)
    tailgate_detector = TailgateDetector(zone, event_gap_seconds=event_gap_seconds)

    # Throttled to a report roughly once per percentage point rather than
    # every frame: the filesystem result backend (config.py) overwrites one
    # plain file per update with no atomicity, so writing on every single
    # frame made it easy for a concurrent GET /jobs/{id} read to land
    # mid-write and see a corrupt half-old/half-new file (surfaces as a
    # kombu "Extra data" JSONDecodeError in services/job_service.py).
    _last_reported = -1.0

    def report_progress(fraction: float) -> None:
        nonlocal _last_reported
        if fraction - _last_reported >= 0.01 or fraction >= 1.0:
            if int(fraction * 4) > int(max(_last_reported, 0) * 4):
                logger.info("job %s: %d%% processed", self.request.id, int(fraction * 100))
            _last_reported = fraction
            self.update_state(state="PROCESSING", meta={"progress": fraction})

    def save_violation_screenshot(frame, index):
        # Local disk stays the source of truth; the MinIO copy is a
        # best-effort mirror (no-op when MinIO isn't configured) so
        # GET /nvr/images/{date} can hand out direct image URLs.
        screenshot_path = violation_screenshot_path_for(self.request.id, index)
        cv2.imwrite(str(screenshot_path), frame)
        mirrored = upload_violation_screenshot(self.request.id, index, screenshot_path)
        logger.info(
            "job %s: violation %d detected - screenshot saved %s (minio mirrored: %s)",
            self.request.id, index, screenshot_path.name, mirrored,
        )

    restricted_monitor = RestrictedZoneMonitor(RESTRICTED_ZONE) if RESTRICTED_ZONE else None
    scanner_presence = ScannerPresence(SCANNER_ROIS, PUNCHER_MARGIN_PIXELS) if (PUNCHER_CHECK and SCANNER_ROIS) else None
    restricted_shots = {}

    def save_restricted_screenshot(frame, index):
        path = restricted_screenshot_path_for(self.request.id, index)
        cv2.imwrite(str(path), frame)
        restricted_shots[index] = path.name
        upload_violation_screenshot(self.request.id, index, path, kind="restricted")
        logger.info("job %s: restricted-area entry %d - screenshot saved %s", self.request.id, index, path.name)

    def save_passage_sheet(frames, index):
        sheet = make_sheet(frames)
        if sheet is not None:
            try:
                cv2.imwrite(str(passage_sheet_path_for(self.request.id, index)), sheet, [cv2.IMWRITE_JPEG_QUALITY, 80])
            except Exception:
                logger.warning("job %s: could not save contact sheet %d", self.request.id, index)

    def save_passage_screenshot(frame, index):
        try:
            cv2.imwrite(str(passage_screenshot_path_for(self.request.id, index)), frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
        except Exception:
            logger.warning("job %s: could not save the picture of passage %d", self.request.id, index)

    def save_preview(frame):
        # Write-then-rename so the API never serves a half-written JPEG.
        # Best-effort: a preview problem must never fail the job.
        try:
            height, width = frame.shape[:2]
            if width > PREVIEW_MAX_WIDTH:
                frame = cv2.resize(frame, (PREVIEW_MAX_WIDTH, int(height * PREVIEW_MAX_WIDTH / width)))
            target = preview_path_for(self.request.id)
            temp = target.with_suffix(".tmp.jpg")
            if cv2.imwrite(str(temp), frame, [cv2.IMWRITE_JPEG_QUALITY, 75]):
                os.replace(temp, target)
        except Exception:
            pass

    hand_branch = build_hand_branch()  # None unless SCANNER_ROI + HAND_MODEL_PATH are set
    logger.info("job %s: hand branch %s", self.request.id, "on" if hand_branch is not None else "off")

    try:
        video_seconds = process_video_with_tailgate_detection(
            input_path,
            tracker,
            tailgate_detector,
            progress_callback=report_progress,
            on_violation=save_violation_screenshot,
            hand_branch=hand_branch,
            on_preview=save_preview,
            preview_every=PREVIEW_EVERY_N_ANALYSED_FRAMES,
            restricted_monitor=restricted_monitor,
            on_restricted=save_restricted_screenshot,
            scanner_presence=scanner_presence,
            on_passage=save_passage_screenshot,
            frame_buffer=FrameBuffer() if AI_REVIEW else None,
            on_passage_sheet=save_passage_sheet,
        )
    except Exception:
        logger.exception("job %s: failed while processing %s", self.request.id, input_path)
        raise
    logger.info(
        "job %s: video finished (%.1fs of footage, took %.1fs)",
        self.request.id, video_seconds, time.perf_counter() - started_at,
    )

    start_dt = datetime.fromisoformat(video_start) if video_start else read_video_start(input_path)

    # What the video alone showed, judged without attendance. If attendance can
    # be consulted, a second task redoes the judgment with check-in/out records
    # and get_job_status swaps its result in; until then this stands.
    passages = judge_passages(observe_passages(tailgate_detector.events, hand_branch, scanner_presence))
    attendance = "pending" if start_dt is not None and ATTENDANCE_ENABLED else "unavailable"
    logger.info(
        "job %s: %d passages, %d flagged by camera, video_start=%s, attendance=%s",
        self.request.id, len(passages), len(tailgate_detector.violations), start_dt, attendance,
    )
    if attendance == "unavailable":
        logger.warning(
            "job %s: attendance NOT checked (%s) - verdict is video-only",
            self.request.id,
            "no video start time" if start_dt is None else "ATTENDANCE_ENABLED is false (MONGO_URI unset?)",
        )
    for i, passage in enumerate(passages):
        logger.info(
            "job %s: passage %d at %.1fs-%.1fs people=%s directions=%s hand=%s person_hands=%s camera_flagged=%s",
            self.request.id, i, passage["start_time"], passage["end_time"], passage["person_count"],
            passage["directions"], passage["hand"], passage.get("person_hands"), passage["is_candidate"],
        )
    restricted_entries = [
        {**entry, "screenshot_index": i, "has_screenshot": i in restricted_shots}
        for i, entry in enumerate(restricted_monitor.entries if restricted_monitor else [])
    ]
    if attendance == "pending":
        logger.info("job %s: attendance check queued", self.request.id)
        attendance_check_task.apply_async(
            args=[passages, start_dt.isoformat(), video_seconds, restricted_entries],
            task_id=attendance_task_id(self.request.id),
        )

    totals = {"in": 0, "out": 0, "unknown": 0}
    for passage in passages:
        for direction, count in passage["directions"].items():
            totals[direction] = totals.get(direction, 0) + count
    logger.info(
        "job %s: totals - check-in %d, check-out %d, direction unknown %d",
        self.request.id, totals["in"], totals["out"], totals["unknown"],
    )

    logger.info("job %s: %d restricted-area entries", self.request.id, len(restricted_entries))
    if attendance != "pending":
        _prune_passage_screenshots(self.request.id, passages)

    return {
        "restricted_entries": restricted_entries,
        "reconciliation": reconcile(passages),
        "check_in_count": totals["in"],
        "check_out_count": totals["out"],
        "direction_unknown_count": totals["unknown"],
        "passage_count": len(passages),
        # Passages the camera alone flagged (2+ people the same way); each has
        # a screenshot at the same index. "status" is the call so far - final
        # once "attendance" is no longer "pending".
        "violation_count": len(tailgate_detector.violations),
        "violations": violations_from(passages),
        "passages": slim_passages(passages),
        "status_counts": count_statuses(passages),
        "attendance": attendance,
        "video_start": start_dt.isoformat() if start_dt is not None else None,
    }


def attendance_task_id(job_id: str) -> str:
    return f"{job_id}-attendance"


@celery_app.task(name="attendance_check_task", bind=True)
def attendance_check_task(self, passages: list, video_start: str, video_seconds: float, restricted_entries: list | None = None):
    """Matches check-in/out records to a job's passages and returns the final
    judgment. Takes the passages the video task produced (their camera facts
    are all it needs), so it never touches the video and can be re-run later
    if the attendance data wasn't there yet."""
    start_dt = datetime.fromisoformat(video_start)
    offset = timedelta(seconds=VIDEO_TIME_OFFSET_SECONDS)
    padding = timedelta(seconds=max(SWIPE_WINDOW_BEFORE_SECONDS, SWIPE_WINDOW_AFTER_SECONDS))
    swipes = fetch_swipes(start_dt + offset - padding, start_dt + offset + timedelta(seconds=video_seconds) + padding)

    logger.info(
        "attendance check: window %s +%.0fs, swipes=%s",
        start_dt + offset, video_seconds, "unavailable" if swipes is None else len(swipes),
    )
    judged = judge_passages(passages, start_dt, swipes)
    _ai_review_flagged(self.request.id.removesuffix("-attendance"), judged)
    for i, p in enumerate(judged):
        logger.info(
            "attendance check: passage %d people=%s swipes=%s hand=%s -> %s (%s)",
            i, p.get("directions"), p.get("swipes"), p.get("hand"), p.get("status"), p.get("reason"),
        )
    if swipes is not None:
        _drop_cleared_screenshots(self.request.id.removesuffix("-attendance"), judged)

    _prune_passage_screenshots(self.request.id.removesuffix("-attendance"), judged)
    violations = violations_from(judged)
    restricted = check_restricted_entries(restricted_entries or [], start_dt, swipes)
    # A check-in/out recorded right around the entry matches it: not flagged.
    cleared = [e for e in restricted if e.get("attendance") == "swipe_nearby"]
    restricted = [e for e in restricted if e.get("attendance") != "swipe_nearby"]
    if cleared:
        logger.info("attendance check: %d restricted-area entries matched a check-in/out, not flagged", len(cleared))
    reconciliation = reconcile(judged, swipes)
    logger.info("attendance check: people vs swipes %s", reconciliation)
    return {
        "restricted_entries": restricted,
        "reconciliation": reconciliation,
        "violation_count": len(violations),
        "violations": violations,
        "passages": slim_passages(judged),
        "status_counts": count_statuses(judged),
        "attendance": "available" if swipes is not None else "unavailable",
    }


def _ai_review_flagged(job_id: str, judged: list) -> None:
    """Second opinion on each passage the rules flagged (see core/ai_review.py). A confident "not a
    violation" clears it; anything else keeps the rule verdict and just records what the model said.
    The contact sheets are deleted afterwards either way."""
    for index, passage in enumerate(judged):
        path = passage_sheet_path_for(job_id, index)
        try:
            if AI_REVIEW and passage["status"] == "possible_tailgating" and path.exists():
                verdict = ai_review(path.read_bytes(), passage)
                if verdict is not None:
                    passage["ai_review"] = verdict
                    logger.info("job %s: AI review of passage %d -> %s", job_id, index, verdict)
                    if verdict["violation"] is False and verdict["confidence"] == "high":
                        passage["reason"] = f"cleared by AI review: {verdict['reason']} (rules said: {passage['reason']})"
                        passage["status"] = "normal"
                        passage["swipe_mismatch"] = False
                    elif verdict["violation"] is True:
                        passage["reason"] = f"{passage['reason']} | AI review: {verdict['reason']}"
        finally:
            path.unlink(missing_ok=True)


def _prune_passage_screenshots(job_id: str, passages: list) -> None:
    """Passage pictures are only kept for passages that are not normal (violation or review)."""
    for index, passage in enumerate(passages):
        path = passage_screenshot_path_for(job_id, index)
        if passage["status"] == "normal" and not passage.get("swipe_mismatch"):
            path.unlink(missing_ok=True)
            delete_violation_screenshot(job_id, index, kind="passages")
        elif path.exists():
            upload_violation_screenshot(job_id, index, path, kind="passages")


def _drop_cleared_screenshots(job_id: str, judged: list) -> None:
    """A camera-flagged passage whose people all have a matching check-in/out
    (status normal) is not a violation, so its screenshot is deleted."""
    for index, passage in candidate_indexes(judged):
        if passage["status"] != "normal":
            continue
        path = violation_screenshot_path_for(job_id, index)
        path.unlink(missing_ok=True)
        delete_violation_screenshot(job_id, index)
        logger.info("job %s: passage at %.1fs matched check-in/out, screenshot %d removed", job_id, passage["start_time"], index)
