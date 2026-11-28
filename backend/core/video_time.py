"""Works out when a recording started, so video seconds can become clock times
that line up with the attendance (check-in / check-out) records."""

import re
from datetime import datetime

from backend.config import VIDEO_START_FILENAME_REGEX

_PATTERN = re.compile(VIDEO_START_FILENAME_REGEX)


def parse_video_start(filename: str) -> datetime | None:
    """Reads the start time out of an NVR file name such as
    "ch01_20261021000000.mp4" or "2026-10-21_00-00-00.mp4"; None if the name
    has no plausible timestamp (the caller then can't match attendance)."""
    match = _PATTERN.search(filename)
    if not match:
        return None
    try:
        return datetime(*(int(g) for g in match.groups()))
    except ValueError:
        return None
