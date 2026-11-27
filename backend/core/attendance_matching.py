"""Assigns attendance swipes to the passage events they belong to."""

from dataclasses import dataclass
from datetime import datetime, timedelta

from backend.config import SWIPE_WINDOW_AFTER_SECONDS, SWIPE_WINDOW_BEFORE_SECONDS, VIDEO_TIME_OFFSET_SECONDS


@dataclass
class Swipe:
    time: datetime
    log_type: str  # "in" / "out"
    employee: str | None = None
    employee_name: str | None = None
    device_id: str | None = None


def event_window(event, video_start, before=SWIPE_WINDOW_BEFORE_SECONDS, after=SWIPE_WINDOW_AFTER_SECONDS):
    """(start, end) on the attendance clock in which a swipe can belong to this event."""
    offset = timedelta(seconds=VIDEO_TIME_OFFSET_SECONDS)
    start = video_start + offset + timedelta(seconds=event.start_time)
    end = video_start + offset + timedelta(seconds=event.end_time)
    return start - timedelta(seconds=before), end + timedelta(seconds=after)


def assign_swipes(
    events, video_start, swipes, before=SWIPE_WINDOW_BEFORE_SECONDS, after=SWIPE_WINDOW_AFTER_SECONDS, collect=None
):
    """Returns one {"in": n, "out": n} count per event (same order as events).

    Each swipe goes to at most one event, and an event takes at most as many swipes
    as it has people who could have made them (a person going out can only be matched
    by an "out" swipe; one of unknown direction by either). Candidate (swipe, event)
    pairs are taken closest first, so a passage that already has its swipes does not
    soak up the next one - that swipe goes to the next passage that still needs it."""
    windows = [event_window(e, video_start, before, after) for e in events]
    counts = [{"in": 0, "out": 0} for _ in events]

    def room(event, kind):
        directions = getattr(event, "directions", None)
        if directions is None:  # no direction info: any person may use any swipe
            return getattr(event, "person_count", 1)
        return directions.get(kind, 0) + directions.get("unknown", 0)

    pairs = []
    for swipe_index, swipe in enumerate(swipes):
        if swipe.log_type not in ("in", "out"):
            continue
        for i, (lo, hi) in enumerate(windows):
            if not (lo <= swipe.time <= hi) or room(events[i], swipe.log_type) == 0:
                continue
            # distance to the core interval (window minus the before/after padding)
            core_start, core_end = lo + timedelta(seconds=before), hi - timedelta(seconds=after)
            if swipe.time < core_start:
                distance = (core_start - swipe.time).total_seconds()
            elif swipe.time > core_end:
                distance = (swipe.time - core_end).total_seconds()
            else:
                distance = 0.0
            pairs.append((distance, swipe.time, swipe_index, i))

    # Best overall assignment, not nearest-first: matching as many swipes as possible
    # comes first, then the smallest total time distance. (Nearest-first lets an early
    # swipe take a passage's only slot and strands the swipe before it.)
    try:
        import numpy as np
        from scipy.optimize import linear_sum_assignment
    except ImportError:
        np = None

    if np is not None and pairs:
        slots = [(i, k) for i, e in enumerate(events) for k in range(max(1, getattr(e, "person_count", 1) or 1))]
        UNMATCHED = 1000.0  # costlier than any real distance, so matching more always wins
        cost = np.full((len(swipes), len(slots) + len(swipes)), UNMATCHED)
        distance_of = {(swipe_index, i): d for d, _t, swipe_index, i in pairs}
        for swipe_index in range(len(swipes)):
            for column, (i, _k) in enumerate(slots):
                if (swipe_index, i) in distance_of:
                    cost[swipe_index, column] = distance_of[(swipe_index, i)]
        rows, columns = linear_sum_assignment(cost)
        chosen = [(r, slots[c][0]) for r, c in zip(rows, columns) if c < len(slots) and cost[r, c] < UNMATCHED]
    else:
        pairs.sort()
        chosen, used, taken = [], set(), [0] * len(events)
        for _distance, _time, swipe_index, i in pairs:
            people = getattr(events[i], "person_count", None)
            if swipe_index in used or (people is not None and taken[i] >= people):
                continue
            used.add(swipe_index)
            taken[i] += 1
            chosen.append((swipe_index, i))

    for swipe_index, i in sorted(chosen, key=lambda pair: swipes[pair[0]].time):
        swipe = swipes[swipe_index]
        if counts[i][swipe.log_type] >= room(events[i], swipe.log_type):
            continue  # more of this direction than people who could have made them
        counts[i][swipe.log_type] += 1
        if collect is not None:
            collect[i].append(swipe)
    return counts


def check_restricted_entries(entries, video_start, swipes, before=SWIPE_WINDOW_BEFORE_SECONDS, after=SWIPE_WINDOW_AFTER_SECONDS):
    """Restricted-area entries with the check-in/out records around each one added
    (clock_time, nearby_swipes, attendance). A nearby swipe is evidence for a human,
    it does not clear the entry: nothing about a swipe makes walking through the glass
    door allowed. swipes None = no attendance data, so the entry is marked unchecked."""
    offset = timedelta(seconds=VIDEO_TIME_OFFSET_SECONDS)
    checked = []
    for entry in entries:
        when = video_start + offset + timedelta(seconds=entry["time"])
        item = {**entry, "clock_time": when.isoformat()}
        if swipes is None:
            item.update(attendance="unavailable", nearby_swipes=[])
        else:
            near = [
                {"time": s.time.isoformat(), "log_type": s.log_type, "employee_name": s.employee_name, "employee": s.employee}
                for s in swipes
                if when - timedelta(seconds=before) <= s.time <= when + timedelta(seconds=after)
            ]
            item.update(attendance="swipe_nearby" if near else "no_swipe", nearby_swipes=near)
        checked.append(item)
    return checked
