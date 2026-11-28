"""Reads the recording's start time from the clock the camera burns into the
picture (e.g. "28-10-2026 Wed 13:30:13"), for NVR files whose names carry no
timestamp. Used by process_video_task only when no video_start was given.

Several frames are read and must agree (each gives start = overlay time -
position in the video), so one misread digit can't silently shift attendance
matching; with no agreement the result is None and the job runs on video alone.
"""

import logging
import re
from collections import Counter
from datetime import datetime, timedelta

import cv2

from backend.config import VIDEO_CLOCK_OCR_ENABLED, VIDEO_CLOCK_ROI, VIDEO_CLOCK_SAMPLE_SECONDS

logger = logging.getLogger(__name__)

_reader = None
_AGREEMENT_TOLERANCE_SECONDS = 1.5


# OCR often drops a "-" or adds spaces around ":" ("24-11 2026", "14:06 : 14"), so the
# separators are optional/loose. The year must start with 20 to avoid matching stray digits.
_DATE = re.compile(r"(\d{2})\s*[-/.]?\s*(\d{2})\s*[-/.]?\s*(20\d{2})")
_TIME = re.compile(r"(\d{2})\s*[:.;]\s*(\d{2})\s*[:.;]\s*(\d{2})")


def parse_overlay_text(text: str) -> datetime | None:
    """Finds the DD-MM-YYYY date and the HH:MM:SS time in whatever else the OCR
    picked up (the weekday often comes back as stray digits, and the crop can
    include other overlay text): "28-10-2026 Wed 13:30:13" -> 2026-10-28 13:30:13."""
    date = _DATE.search(text)
    if not date:
        return None
    day, month, year = (int(g) for g in date.groups())
    # Stray digits before the clock ("42. 21:40:00") can produce a first match that is not
    # a valid time (42:21:40), so try every candidate position and take the first valid one.
    for pos in range(date.end(), len(text)):
        time = _TIME.match(text, pos)
        if not time:
            continue
        hour, minute, second = (int(g) for g in time.groups())
        try:
            return datetime(year, month, day, hour, minute, second)
        except ValueError:
            continue
    return None


def _crop_clock(frame):
    if VIDEO_CLOCK_ROI:
        x1, y1, x2, y2 = VIDEO_CLOCK_ROI
    else:
        height, width = frame.shape[:2]
        x1, y1, x2, y2 = 0, 0, int(width * 0.6), int(height * 0.15)
    crop = cv2.cvtColor(frame[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY)
    return cv2.resize(crop, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)


def _read_text(crop) -> str:
    global _reader
    if _reader is None:
        import easyocr

        _reader = easyocr.Reader(["en"], gpu=False, verbose=False)
    return " ".join(_reader.readtext(crop, allowlist="0123456789-:/. ", detail=0))


def _most_agreed_start(candidates: list[datetime]) -> datetime | None:
    """The candidate that at least one other candidate lies within tolerance of,
    preferring the one with most support; None if every reading disagrees."""
    best, best_support = None, 0
    for candidate in candidates:
        support = sum(abs((c - candidate).total_seconds()) <= _AGREEMENT_TOLERANCE_SECONDS for c in candidates)
        if support > best_support:
            best, best_support = candidate, support
    return best if best_support >= 2 else None


def read_video_start(video_path: str) -> datetime | None:
    """The recording's start time on the camera clock, or None if it can't be
    read reliably (OCR off/not installed, overlay not found, readings disagree)."""
    if not VIDEO_CLOCK_OCR_ENABLED:
        return None

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return None
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 25
        total_seconds = cap.get(cv2.CAP_PROP_FRAME_COUNT) / fps
        candidates = []
        for offset in VIDEO_CLOCK_SAMPLE_SECONDS:
            if offset >= total_seconds:
                continue
            cap.set(cv2.CAP_PROP_POS_FRAMES, int(offset * fps))
            ok, frame = cap.read()
            if not ok:
                continue
            try:
                shown = parse_overlay_text(_read_text(_crop_clock(frame)))
            except Exception as exc:  # easyocr missing, model download failed, ...
                logger.warning("Video clock OCR unavailable (%s); continuing without a start time", exc)
                return None
            if shown is not None:
                candidates.append(shown - timedelta(seconds=int(offset * fps) / fps))
    finally:
        cap.release()

    start = _most_agreed_start(candidates)
    if start is None:
        logger.warning("Could not read a consistent clock from the video overlay (%d reading(s))", len(candidates))
    return start
