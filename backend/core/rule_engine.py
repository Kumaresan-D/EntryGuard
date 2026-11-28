"""Hybrid decision for one passage: what the camera saw vs what the
attendance log recorded -> Normal / Possible Tailgating / Review Required.

Pure logic, no I/O: people come from the tailgate detector (per direction),
swipes from the attendance matcher (per log_type), so every rule is easy to
test on its own.
"""

from dataclasses import dataclass

from backend.config import LOW_CONFIDENCE_THRESHOLD

NORMAL = "normal"
POSSIBLE_TAILGATING = "possible_tailgating"
REVIEW_REQUIRED = "review_required"

HAND_LIKELY = "likely"
HAND_NONE = "none"
HAND_UNKNOWN = "unknown"


@dataclass
class Decision:
    status: str
    reason: str
    violation: bool = False  # a violation even if the camera did not flag the passage


def classify(people_by_direction, swipes_by_type, min_confidence=None, hand=None, person_hands=None) -> Decision:
    """people_by_direction: {"in": n, "out": n, "unknown": n} from the camera.
    swipes_by_type: {"in": n, "out": n} from the attendance log, or None when
    no attendance data could be consulted. min_confidence: the lowest person
    detection confidence at entry in this passage. hand: "likely" / "none" /
    "unknown", or None when the hand branch is off. person_hands: one
    "likely" / "none" / "unknown" per person in the passage (who touched the
    scanner), or None/[] when the hand branch is off."""
    people = sum(people_by_direction.values())
    touched = sum(1 for h in (person_hands or []) if h["hand"] == HAND_LIKELY)
    untouched = sum(1 for h in (person_hands or []) if h["hand"] == HAND_NONE)

    if swipes_by_type is None:
        # Nothing to verify against: one person is fine as before, several
        # can't be told apart from two legitimate swipes, so a human looks.
        if people <= 1:
            return Decision(NORMAL, "one person, no attendance data to check")
        if person_hands and untouched > 0 and touched > 0:
            return Decision(
                POSSIBLE_TAILGATING,
                f"{people} people crossed, {touched} touched the scanner and {untouched} did not (no attendance data)",
            )
        if person_hands and touched == people:
            return Decision(NORMAL, f"{people} people crossed and each touched the scanner (no attendance data)")
        return Decision(REVIEW_REQUIRED, f"{people} people crossed but no attendance data to check")

    # Match direction by direction; people of unknown direction can use any
    # swipe the known-direction people didn't need.
    extra = 0
    leftover_swipes = 0
    for direction in ("in", "out"):
        people_here = people_by_direction.get(direction, 0)
        swipes_here = swipes_by_type.get(direction, 0)
        extra += max(0, people_here - swipes_here)
        leftover_swipes += max(0, swipes_here - people_here)
    unknown = people_by_direction.get("unknown", 0)
    extra += max(0, unknown - leftover_swipes)
    unmatched_swipes = max(0, leftover_swipes - unknown)

    if extra > 0:
        reason = f"{people} people crossed, {sum(swipes_by_type.values())} check-in/out recorded"
        if min_confidence is not None and min_confidence < LOW_CONFIDENCE_THRESHOLD:
            return Decision(REVIEW_REQUIRED, f"{reason}, but detection confidence is low ({min_confidence:.2f})")
        if person_hands:
            swipes_total = sum(swipes_by_type.values())
            if touched > swipes_total:
                return Decision(
                    REVIEW_REQUIRED,
                    f"{reason}, but {touched} touched the scanner - a swipe record may be missing or the clocks differ",
                )
            if untouched >= extra:
                return Decision(
                    POSSIBLE_TAILGATING,
                    f"{reason}: {untouched} person(s) crossed without touching the scanner",
                )
            return Decision(REVIEW_REQUIRED, f"{reason}, but who touched the scanner could not be determined")
        if hand == HAND_UNKNOWN:
            return Decision(REVIEW_REQUIRED, f"{reason}, but the scanner interaction could not be determined")
        return Decision(POSSIBLE_TAILGATING, f"{reason}: {extra} without a matching record")

    if unmatched_swipes > 0:
        return Decision(REVIEW_REQUIRED, "check-in/out recorded but nobody was seen crossing (missed detection?)")

    # Counts match. The hand classifier is too weak to overrule that on its own ("the
    # scanner was touched by someone who did not cross" fired on matching records), so
    # "who badged" is left to the position-based check in judge_passages.
    return Decision(NORMAL, f"{people} people, {sum(swipes_by_type.values())} matching check-in/out")
