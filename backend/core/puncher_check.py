"""Was the person who crossed the person who badged?

Pure logic. For each swipe matched to a passage, the person nearest the
scanner at that moment is the puncher. Violation: the people who crossed were never
at the scanner (crossed on another's swipe).
"""

from backend.config import PUNCHER_WINDOW_SECONDS

PUNCHER_STAY_SECONDS = 1.5  # still in view this long after the crossing = stayed behind


def check_puncher(fact, swipe_video_times, window=PUNCHER_WINDOW_SECONDS):
    """Returns None (nothing wrong / can't tell) or {"verdict": "violation",
    "reason": str, "punchers": [...], "crossers": [...]}.

    fact: a passage fact with "track_ids" (who crossed) and "scanner_presence"
    (who was near the scanner around it).
    swipe_video_times: each matched swipe's time in video seconds.
    """
    presence = fact.get("scanner_presence") or []
    crossers = set(fact.get("track_ids") or [])
    if not presence or not swipe_video_times or not crossers:
        return None

    punchers, near = set(), set()
    for swipe_time in swipe_video_times:
        best = None
        for person in presence:
            distances = [s[1] for s in person["samples"] if abs(s[0] - swipe_time) <= window]
            if not distances:
                continue
            near.add(person["track_id"])
            if best is None or min(distances) < best[0]:
                best = (min(distances), person["track_id"])
        if best is not None:
            punchers.add(best[1])

    if not punchers or punchers <= crossers:
        return None  # nobody identifiable at the scanner, or everyone who badged also crossed

    names = lambda ids: ", ".join(f"#{i}" for i in sorted(ids))
    info = {"punchers": sorted(punchers), "crossers": sorted(crossers)}

    if near & crossers:
        # The people who crossed were at the scanner too. With bunched-up people the tracker
        # often gives the same person a new ID, so "different ID" alone proves nothing. It does
        # when the person who badged is still standing there after the other one has crossed:
        # they badged and stayed, someone else went through.
        end = fact.get("end_time")
        last_seen = {p["track_id"]: p.get("last_seen") for p in presence}
        stayed = [
            i for i in punchers
            if end is not None and last_seen.get(i) is not None and last_seen[i] >= end + PUNCHER_STAY_SECONDS
        ]
        if not stayed:
            return None
        return {
            "verdict": "violation",
            "reason": f"{names(stayed)} badged at the scanner and stayed on this side, while {names(crossers)} crossed - "
            "crossed on another person's swipe",
            **info,
        }
    return {
        "verdict": "violation",
        "reason": f"swipe made by {names(punchers)} at the scanner, but {names(crossers)} crossed without being "
        "at the scanner - crossed on another person's swipe",
        **info,
    }


def swipe_evidence(fact, swipes, window=PUNCHER_WINDOW_SECONDS):
    """swipes: [(video_seconds, "in" | "out", employee_name)]. One dict per swipe saying who was
    nearest the scanner at that moment (the puncher), how far away, and who crossed - so any
    verdict can be checked later."""
    presence = fact.get("scanner_presence") or []
    crossers = fact.get("track_ids") or []
    evidence = []
    for swipe_time, log_type, name in swipes:
        best = None
        for person in presence:
            near = [s[1] for s in person["samples"] if abs(s[0] - swipe_time) <= window]
            if near and (best is None or min(near) < best[1]):
                best = (person["track_id"], min(near))
        evidence.append(
            {
                "swipe_time": round(swipe_time, 1),
                "log_type": log_type,
                "employee": name,
                "puncher": best[0] if best else None,
                "distance_to_scanner": round(best[1]) if best else None,
                "crossers": crossers,
            }
        )
    return evidence
