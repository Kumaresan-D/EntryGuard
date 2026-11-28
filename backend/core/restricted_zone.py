"""Restricted area: anyone who walks through it is a violation.

Separate from the turnstile passage zone: that one groups people into
passages and compares them with swipes, this one has no "allowed" case at
all (it covers the glass door beside the turnstile, which is not a way in).

Standing or lingering near the door is not a violation; opening it and
walking through is. Someone who stays inside longer than
RESTRICTED_MAX_DWELL_SECONDS without crossing is loitering and never counts. So a person only counts once, while inside the zone,
they have moved at least RESTRICTED_MIN_CROSSING_PIXELS within the last
RESTRICTED_CROSSING_WINDOW_SECONDS (i.e. a real walking pace - slow drift
or box jitter never adds up). If RESTRICTED_CROSS_DIRECTION is set, that
movement must also be along that direction (the way people go through the
door), so someone pacing sideways in front of it doesn't count either.
"""

import logging
from collections import deque

from backend.config import (
    RESTRICTED_CROSS_DIRECTION,
    RESTRICTED_CROSSING_WINDOW_SECONDS,
    RESTRICTED_MAX_DWELL_SECONDS,
    RESTRICTED_MIN_CROSSING_PIXELS,
    RESTRICTED_MIN_STRAIGHTNESS,
    RESTRICTED_TRAVERSE_FRACTION,
)
from backend.core.tailgate_detector import _point_in_polygon

logger = logging.getLogger(__name__)


class RestrictedZoneMonitor:
    def __init__(
        self,
        zone,
        min_crossing_distance=RESTRICTED_MIN_CROSSING_PIXELS,
        window_seconds=RESTRICTED_CROSSING_WINDOW_SECONDS,
        cross_direction=RESTRICTED_CROSS_DIRECTION,
    ):
        self.zone = zone
        self.min_crossing_distance = min_crossing_distance
        self.window_seconds = window_seconds
        self.cross_direction = cross_direction  # unit (dx, dy) in image coordinates, or None
        # A crossing must cover this much of the area's longest span (corner to corner).
        corners = list(zone)
        span = max(((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5 for a in corners for b in corners)
        self.traverse_distance = max(min_crossing_distance, RESTRICTED_TRAVERSE_FRACTION * span)
        self.entries = []  # {"track_id", "time", "confidence"} - one per person, when they crossed
        self._seen_track_ids = set()
        self.max_dwell = RESTRICTED_MAX_DWELL_SECONDS
        self._entered = {}  # track_id -> time first seen inside (this visit)
        self._loiterers = set()  # stayed too long to be walking through
        self._visit = {}  # track_id -> {"entry": (x, y, t), "last": (x, y, t), "seen": t, "conf": c} for the current stay

    def _moved(self, start, point):
        dx, dy = point[0] - start[0], point[1] - start[1]
        if self.cross_direction is not None:
            return dx * self.cross_direction[0] + dy * self.cross_direction[1]
        return (dx * dx + dy * dy) ** 0.5

    def _finish_visit(self, track_id, time_seconds):
        """The person left the zone (or was lost): it counts as a crossing only if they
        got from where they stepped in to where they left at a walking pace. Someone who
        stepped in and stopped never gets here, so waiting by the door is not flagged."""
        visit = self._visit.pop(track_id, None)
        if visit is None or track_id in self._seen_track_ids or track_id in self._loiterers:
            return None
        (x0, y0, t0), (x1, y1, t1) = visit["entry"], visit["last"]
        elapsed = max(t1 - t0, 1e-6)
        distance = self._moved((x0, y0), (x1, y1))
        # Walking THROUGH the area = getting from one side of it to the other, in a fairly straight
        # line, at a walking pace. Standing in it (even shifting about, or with a jittery box) fails
        # the span test; pacing back and forth fails the straightness test.
        straight = (((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5) / max(visit["path"], 1e-6)
        if (
            distance < self.traverse_distance
            or straight < RESTRICTED_MIN_STRAIGHTNESS
            or distance / elapsed < self.min_crossing_distance / self.window_seconds
        ):
            return None
        self._seen_track_ids.add(track_id)
        entry = {"track_id": int(track_id), "time": time_seconds, "confidence": float(visit["conf"])}
        self.entries.append(entry)
        logger.warning("RESTRICTED AREA: person #%s crossed at %.1fs (confidence %.2f)", track_id, time_seconds, visit["conf"])
        return entry

    def update(self, tracked_detections, time_seconds):
        """tracked_detections: (x1, y1, x2, y2, confidence, track_id). Returns the
        entries created by this frame (people who finished crossing the area)."""
        new_entries = []
        present = set()
        for x1, y1, x2, y2, confidence, track_id in tracked_detections:
            present.add(track_id)
            point = ((x1 + x2) / 2, y2)  # foot point, as for the turnstile zone
            if not _point_in_polygon(point, self.zone):
                entry = self._finish_visit(track_id, time_seconds)
                if entry:
                    new_entries.append(entry)
                self._entered.pop(track_id, None)
                continue
            visit = self._visit.setdefault(track_id, {"entry": (*point, time_seconds), "path": 0.0})
            if "last" in visit:
                visit["path"] += ((point[0] - visit["last"][0]) ** 2 + (point[1] - visit["last"][1]) ** 2) ** 0.5
            visit.update(last=(*point, time_seconds), seen=time_seconds, conf=confidence)
            entered = self._entered.setdefault(track_id, time_seconds)
            if time_seconds - entered > self.max_dwell:
                # Walking through takes a few seconds; staying longer is standing/loitering.
                self._loiterers.add(track_id)
        # A track that vanished while inside (walked out of view through the door) has finished too.
        for track_id in [t for t, v in self._visit.items() if t not in present and time_seconds - v["seen"] > 1.0]:
            entry = self._finish_visit(track_id, time_seconds)
            if entry:
                new_entries.append(entry)
        return new_entries
