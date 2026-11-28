"""Detects tailgating at a turnstile from CCTV alone (no eSSL access-log correlation yet).

The eSSL device authorizes one person per activation, but the physical gate
doesn't stop a second person from following through during that same cycle.
Without the access-log/API wired in yet, we can't check against the actual
authorized event - instead, we infer a "passage event" purely from timing:
distinct tracked people entering the turnstile zone within event_gap_seconds
of each other are assumed to be the same physical turnstile cycle. An event
with more than one distinct person is flagged as a possible tailgating
violation. Once the eSSL API is wired in, an event should instead be bounded
by the device's own authorization timestamps rather than this time-gap guess.
"""


import logging
from collections import Counter, deque

from backend.config import (
    DIRECTION_LOOKBACK_SECONDS,
    ENTRY_DIRECTION,
    HEAD_MERGE_PIXELS,
    HEAD_MERGE_SECONDS,
    HEAD_MIN_CONFIDENCE,
    HEAD_ZONE,
    MERGED_BOX_ASPECT_RATIO,
    MIN_TRACK_SECONDS,
    RETURN_BACK_FRACTION,
    RETURN_CHECK,
    RETURN_LEAVE_SECONDS,
    REENTRY_SECONDS,
    RETURN_MIN_EXCURSION_PIXELS,
    MIN_DIRECTION_DISTANCE_PIXELS,
)

logger = logging.getLogger(__name__)

DIRECTION_IN = "in"
DIRECTION_OUT = "out"
DIRECTION_UNKNOWN = "unknown"


class PassageEvent:
    def __init__(self, start_time):
        self.start_time = start_time
        self.end_time = start_time
        self.track_ids = []
        self.direction_by_track = {}
        self.confidence_by_track = {}
        self.returned = []  # people who stepped into the zone and turned back

    def add(self, track_id, time_seconds, direction=DIRECTION_UNKNOWN, confidence=None):
        if track_id not in self.track_ids:
            self.track_ids.append(track_id)
            self.direction_by_track[track_id] = direction
            self.confidence_by_track[track_id] = confidence
        self.end_time = time_seconds

    @property
    def min_confidence(self):
        """Lowest detection confidence at entry among this passage's people (None if unrecorded)."""
        known = [c for c in self.confidence_by_track.values() if c is not None]
        return min(known) if known else None

    @property
    def person_count(self):
        return len(self.track_ids)

    @property
    def directions(self):
        counts = Counter(self.direction_by_track.values())
        return {d: counts.get(d, 0) for d in (DIRECTION_IN, DIRECTION_OUT, DIRECTION_UNKNOWN)}

    @property
    def is_violation(self):
        """More than one person going the same way. People of unknown
        direction count toward both ways (the conservative choice), so with no
        direction configured this is simply person_count > 1, as before; one
        person in and one out is not tailgating."""
        counts = self.directions
        unknown = counts[DIRECTION_UNKNOWN]
        return max(counts[DIRECTION_IN], counts[DIRECTION_OUT]) + unknown > 1


def _point_in_polygon(point, vertices):
    """Ray-casting point-in-polygon test: works for any simple polygon (in
    any vertex order/orientation), not just a triangle."""
    x, y = point
    inside = False
    x1, y1 = vertices[-1]
    for x2, y2 in vertices:
        if (y1 > y) != (y2 > y):
            x_intersect = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if x < x_intersect:
                inside = not inside
        x1, y1 = x2, y2
    return inside


class TailgateDetector:
    def __init__(
        self,
        zone,
        event_gap_seconds,
        entry_direction=ENTRY_DIRECTION,
        direction_lookback_seconds=DIRECTION_LOOKBACK_SECONDS,
        min_direction_distance=MIN_DIRECTION_DISTANCE_PIXELS,
    ):
        """zone is (v1, v2, ..., vN): the vertices of the turnstile passage
        polygon, in any order/orientation. entry_direction is a unit (dx, dy)
        in image coordinates for "check-in", or None when unknown."""
        self.zone = zone
        self._vertices = zone
        self.event_gap_seconds = event_gap_seconds
        self.entry_direction = entry_direction
        self.direction_lookback_seconds = direction_lookback_seconds
        self.min_direction_distance = min_direction_distance

        self.events = []
        self._current_event = None
        self._was_inside = {}
        self._registered_track_ids = set()
        self._first_seen = {}  # track_id -> time first tracked
        self._last_inside = {}  # track_id -> last time it was in the zone
        self._event_of_track = {}  # registered track_id -> its PassageEvent
        self._zone_path = {}  # track_id -> {"start", "values", "last_inside"} while in the zone
        self._recent_heads = []  # (time, x, y) of recently registered people
        self._history = {}  # track_id -> deque of (time, x, y) within the lookback window

    def _direction_for(self, track_id, point, time_seconds):
        """in/out from how the person moved over the lookback window up to
        now (the moment they enter the zone); unknown if there is no entry
        direction configured or they barely moved."""
        if self.entry_direction is None:
            return DIRECTION_UNKNOWN
        _t, x0, y0 = self._history[track_id][0]
        dx, dy = point[0] - x0, point[1] - y0
        if (dx * dx + dy * dy) ** 0.5 < self.min_direction_distance:
            return DIRECTION_UNKNOWN
        along = dx * self.entry_direction[0] + dy * self.entry_direction[1]
        if along > 0:
            return DIRECTION_IN
        if along < 0:
            return DIRECTION_OUT
        return DIRECTION_UNKNOWN

    def _is_inside(self, point):
        return _point_in_polygon(point, self._vertices)

    def update(self, tracked_detections, time_seconds):
        """tracked_detections: (x1, y1, x2, y2, confidence, track_id) tuples.
        time_seconds: this frame's timestamp within the video.
        """
        for x1, y1, x2, y2, confidence, track_id in tracked_detections:
            point = ((x1 + x2) / 2, y2)  # bottom-center: approximates where the person is standing
            inside = self._is_inside(point)
            head = ((x1 + x2) / 2, y1)
            head_only = False
            if not inside and HEAD_ZONE and confidence >= HEAD_MIN_CONFIDENCE and _point_in_polygon(head, HEAD_ZONE):
                # Lower body hidden: count the person by where their head is instead.
                inside = head_only = True
            was_inside = self._was_inside.get(track_id, False)
            age = time_seconds - self._first_seen.setdefault(track_id, time_seconds)

            history = self._history.setdefault(track_id, deque())
            history.append((time_seconds, point[0], point[1]))
            while history[0][0] < time_seconds - self.direction_lookback_seconds:
                history.popleft()

            # Only a track's first zone entry counts as its passage moment -
            # ignores jitter if the same person flickers in/out near the edge.
            reentry = (
                REENTRY_SECONDS > 0
                and track_id in self._registered_track_ids
                and not was_inside
                and time_seconds - self._last_inside.get(track_id, time_seconds) >= REENTRY_SECONDS
            )
            if inside:
                self._last_inside[track_id] = time_seconds
            if inside and age >= MIN_TRACK_SECONDS and (track_id not in self._registered_track_ids or reentry):
                self._registered_track_ids.add(track_id)
                self._recent_heads = [h for h in self._recent_heads if time_seconds - h[0] <= HEAD_MERGE_SECONDS]
                if head_only and any(
                    ((head[0] - hx) ** 2 + (head[1] - hy) ** 2) ** 0.5 < HEAD_MERGE_PIXELS for _t, hx, hy in self._recent_heads
                ):
                    self._was_inside[track_id] = inside
                    continue  # a fragment of someone already counted
                self._recent_heads.append((time_seconds, head[0], head[1]))
                direction = self._direction_for(track_id, point, time_seconds)
                self._register_entry(track_id, time_seconds, direction, confidence)
                self._event_of_track[track_id] = self._current_event
                height = y2 - y1
                if MERGED_BOX_ASPECT_RATIO and height > 0 and (x2 - x1) / height > MERGED_BOX_ASPECT_RATIO:
                    # One box too wide for one person: two people side by side that
                    # detection could not separate. Count the second one (negative id).
                    logger.info("track #%s box is %.2f wide per height - counted as two people", track_id, (x2 - x1) / height)
                    self._register_entry(-int(track_id), time_seconds, direction, confidence)

            self._was_inside[track_id] = inside
            if RETURN_CHECK and self.entry_direction is not None:
                # Foot points only: a head-only reading is hundreds of pixels away from the feet,
                # and mixing the two would look like a long walk.
                along = point[0] * self.entry_direction[0] + point[1] * self.entry_direction[1]
                if inside and not head_only:
                    path = self._zone_path.setdefault(track_id, {"start": along, "values": [], "last_inside": time_seconds})
                    path["values"].append(along - path["start"])
                    path["last_inside"] = time_seconds

        if RETURN_CHECK and self.entry_direction is not None:
            self._check_returns(time_seconds)

    def _check_returns(self, time_seconds, final=False):
        """Evaluates people who were in the zone but are no longer (or the video ended):
        a person who went some way along the lane and came back turned back."""
        for track_id in list(self._zone_path):
            path = self._zone_path[track_id]
            if not final and time_seconds - path["last_inside"] < RETURN_LEAVE_SECONDS:
                continue
            del self._zone_path[track_id]
            event = self._event_of_track.get(track_id)
            values = path["values"]
            if event is None or not values:
                continue
            peak = max(values, key=abs)
            if abs(peak) < RETURN_MIN_EXCURSION_PIXELS:
                continue
            back = values[-1] * (1 if peak > 0 else -1)  # how far still along the way they went
            if back <= RETURN_BACK_FRACTION * abs(peak) and track_id not in event.returned:
                event.returned.append(track_id)
                logger.info("person #%s entered the zone and turned back (went %.0fpx, ended %.0fpx)", track_id, abs(peak), abs(values[-1]))

    def _register_entry(self, track_id, time_seconds, direction=DIRECTION_UNKNOWN, confidence=None):
        logger.info(
            "person #%s entered the zone at %.1fs direction=%s confidence=%s",
            track_id, time_seconds, direction, f"{confidence:.2f}" if confidence is not None else None,
        )
        if self._current_event is not None and time_seconds - self._current_event.end_time <= self.event_gap_seconds:
            self._current_event.add(track_id, time_seconds, direction, confidence)
        else:
            if self._current_event is not None:
                self.events.append(self._current_event)
            self._current_event = PassageEvent(time_seconds)
            self._current_event.add(track_id, time_seconds, direction, confidence)

    def finalize(self):
        """Call once after the whole video is processed to flush the last open event."""
        if RETURN_CHECK and self.entry_direction is not None:
            self._check_returns(0.0, final=True)
        if self._current_event is not None:
            self.events.append(self._current_event)
            self._current_event = None

    @property
    def violations(self):
        return [event for event in self.events if event.is_violation]

    @property
    def live_passage_count(self):
        """Passages so far, including the still-open event (for a live overlay while processing)."""
        return len(self.events) + (1 if self._current_event is not None else 0)

    @property
    def live_violation_count(self):
        count = len(self.violations)
        if self._current_event is not None and self._current_event.is_violation:
            count += 1
        return count

    @property
    def current_event_is_violation(self):
        return self._current_event is not None and self._current_event.is_violation
