"""Combines what the camera saw with the attendance log and the hand branch
into one decision per passage event (steps 4-6 of docs/entryguard_flow.png).

Split in two so the slow, data-dependent half can run later in its own Celery
task: observe_passages records what the video showed (needs the live hand
branch and detector state), judge_passages adds attendance and the verdict
(needs only plain data, so it can be re-run once check-in/out records exist).
"""

import logging
from datetime import timedelta
from types import SimpleNamespace

from backend.config import PUNCHER_WINDOW_SECONDS, SWIPE_WINDOW_AFTER_SECONDS, SWIPE_WINDOW_BEFORE_SECONDS, VIDEO_TIME_OFFSET_SECONDS
from backend.core.attendance_matching import assign_swipes, event_window
from backend.core.puncher_check import check_puncher, swipe_evidence
from backend.core.rule_engine import Decision, NORMAL, POSSIBLE_TAILGATING, REVIEW_REQUIRED, classify


logger = logging.getLogger(__name__)


def slim_passages(passages) -> list[dict]:
    """Passages without the bulky per-person scanner samples (for API results)."""
    return [{k: v for k, v in p.items() if k != "scanner_presence"} for p in passages]


def observe_passages(events, hand_branch=None, scanner_presence=None) -> list[dict]:
    """What the video alone established for each event, in order."""
    facts = []
    for event in events:
        hand = None
        person_hands = None
        if hand_branch is not None:
            window = (event.start_time - SWIPE_WINDOW_BEFORE_SECONDS, event.end_time + SWIPE_WINDOW_AFTER_SECONDS)
            hand = hand_branch.result_between(*window)
            # Who touched the scanner: one reading per person in this passage.
            person_hands = [
                {"track_id": tid, "hand": hand_branch.person_result(tid, *window)} for tid in event.track_ids
            ]
        facts.append(
            {
                "start_time": event.start_time,
                "end_time": event.end_time,
                "person_count": event.person_count,
                "directions": event.directions,
                "min_confidence": event.min_confidence,
                "hand": hand,
                "person_hands": person_hands,
                "track_ids": [int(t) for t in event.track_ids],
                "turned_back": [int(t) for t in event.returned],
                "scanner_presence": (
                    scanner_presence.window(
                        event.start_time - SWIPE_WINDOW_BEFORE_SECONDS - PUNCHER_WINDOW_SECONDS,
                        event.end_time + SWIPE_WINDOW_AFTER_SECONDS + PUNCHER_WINDOW_SECONDS,
                    )
                    if scanner_presence is not None
                    else None
                ),
                "is_candidate": event.is_violation,
            }
        )
    return facts


def _stray_swipes(fact, video_start, swipes, used):
    """Swipes inside this passage's window that no passage took (e.g. an IN swipe while
    the person who crossed went OUT): [(video_seconds, log_type, employee_name)]."""
    lo, hi = event_window(SimpleNamespace(**fact), video_start)
    return [
        ((s.time - video_start).total_seconds() - VIDEO_TIME_OFFSET_SECONDS, s.log_type, s.employee_name)
        for s in swipes
        if id(s) not in used and lo <= s.time <= hi
    ]


def judge_passages(facts, video_start=None, swipes=None) -> list[dict]:
    """One dict per passage: the facts plus swipes, clock_time, status and
    reason. video_start (datetime) and swipes (list) are both needed to match
    attendance; without either, swipes is None and the rule engine judges
    from the video alone."""
    swipe_counts = None
    matched = [[] for _ in facts]
    if video_start is not None and swipes is not None:
        # assign_swipes only needs each event's start_time/end_time.
        swipe_counts = assign_swipes([SimpleNamespace(**f) for f in facts], video_start, swipes, collect=matched)

    passages = []
    for i, fact in enumerate(facts):
        counts = swipe_counts[i] if swipe_counts is not None else None
        decision = classify(fact["directions"], counts, fact["min_confidence"], fact["hand"], fact.get("person_hands"))
        if decision.status == NORMAL and matched[i] and video_start is not None:
            # Counts match - but was it the person who badged who crossed?
            offset = VIDEO_TIME_OFFSET_SECONDS
            swipe_times = [(s.time - video_start).total_seconds() - offset for s in matched[i]]
            found = check_puncher(fact, swipe_times)
            if found:
                logger.info("passage %d: puncher check - %s", i, found)
                if found["verdict"] == "violation":
                    decision = Decision(POSSIBLE_TAILGATING, found["reason"], violation=True)
                else:
                    decision = Decision(REVIEW_REQUIRED, found["reason"])
        evidence = []
        if decision.status == POSSIBLE_TAILGATING and swipes is not None and video_start is not None and not matched[i]:
            # Crossed with no matching swipe - but a swipe of the other direction was made
            # right then (someone badged IN while this person went OUT): say who and where.
            used = {id(s) for group in matched for s in group}
            stray = _stray_swipes(fact, video_start, swipes, used)
            if stray:
                evidence = swipe_evidence(fact, stray)
                first = evidence[0]
                went = "/".join(d.upper() for d, n in fact["directions"].items() if n) or "?"
                who = f"#{first['puncher']} at the scanner" if first.get("puncher") is not None else "nobody identified at the scanner"
                swipe_type = first["log_type"].upper()
                if first.get("puncher") in (fact.get("track_ids") or []):
                    # The person who crossed is the one who badged: only the direction guess differs.
                    decision = Decision(
                        NORMAL,
                        f"crossed {went}; the person at the scanner ({who}) is the one who crossed and badged "
                        f"{swipe_type} ({first['employee']}, {first['swipe_time']}s) - not a violation",
                    )
                else:
                    decision = Decision(
                        POSSIBLE_TAILGATING,
                        f"crossed {went}, but the only swipe nearby was {swipe_type} ({first['employee']}, "
                        f"{first['swipe_time']}s, {who}) - badged for someone else or the wrong direction",
                        violation=True,
                    )
        if matched[i] and video_start is not None:
            swipe_info = [
                ((s.time - video_start).total_seconds() - VIDEO_TIME_OFFSET_SECONDS, s.log_type, s.employee_name)
                for s in matched[i]
            ]
            evidence = swipe_evidence(fact, swipe_info)
        if fact.get("turned_back") and decision.status == NORMAL:
            n = len(fact["turned_back"])
            decision = Decision(
                REVIEW_REQUIRED, f"{n} person(s) entered the zone and turned back without crossing - check the video"
            )
        passages.append(
            {
                **fact,
                "clock_time": (
                    (video_start + timedelta(seconds=VIDEO_TIME_OFFSET_SECONDS + fact["start_time"])).isoformat()
                    if video_start is not None
                    else None
                ),
                "swipes": counts,
                "status": decision.status,
                "reason": decision.reason,
                "swipe_mismatch": decision.violation,
                "evidence": evidence,
            }
        )
    return passages


def candidate_indexes(passages) -> list[tuple[int, dict]]:
    """(screenshot index, passage) for each camera-flagged passage, in order -
    the index is the screenshot's file number (assigned during the video pass)."""
    return [(i, p) for i, p in enumerate(p for p in passages if p["is_candidate"])]


def violations_from(passages) -> list[dict]:
    """The camera-flagged passages that were not cleared by a matching
    check-in/out (status normal), carrying the final status/reason and the
    index of their screenshot (which stays fixed even when others are dropped)."""
    screenshot_of = {id(p): index for index, p in candidate_indexes(passages)}
    return [
        {
            "evidence": p.get("evidence"),
            "passage_index": i,  # position in the passages list: its picture is the passage screenshot
            "screenshot_index": screenshot_of.get(id(p)),  # None: not flagged by the camera alone
            "start_time": p["start_time"],
            "end_time": p["end_time"],
            "person_count": p["person_count"],
            "directions": p["directions"],
            "status": p["status"],
            "reason": p["reason"],
            "ai_review": p.get("ai_review"),
        }
        for i, p in enumerate(passages)
        if (p["is_candidate"] and p["status"] != "normal")
        or p["status"] == "possible_tailgating"
        or p.get("swipe_mismatch")
        or (p.get("turned_back") and p["status"] != "normal")
    ]


def reconcile(passages, swipes=None) -> dict:
    """Do the in/out counts match? People the camera saw walking each way vs the
    check-in/out swipes: "matched" = swipes that fell in a passage window, "total" =
    every swipe in the video's time range (None when no swipe data was used)."""
    result = {}
    for direction in ("in", "out"):
        result[direction] = {
            "people": sum(p["directions"].get(direction, 0) for p in passages),
            "swipes_matched": sum((p.get("swipes") or {}).get(direction, 0) for p in passages),
            "swipes_total": sum(1 for s in swipes if s.log_type == direction) if swipes is not None else None,
        }
    return result


def count_statuses(passages) -> dict:
    counts = {"normal": 0, "possible_tailgating": 0, "review_required": 0}
    for passage in passages:
        counts[passage["status"]] += 1
    return counts
