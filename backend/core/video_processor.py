"""Frame-by-frame video processing: read -> track -> detect tailgating -> screenshot on violation.

No output video is produced - the only visual artifact is the frame captured
by on_violation at the moment a passage event becomes a violation.
"""

import cv2

from backend.config import FRAME_SKIP, HAND_MIN_CONFIDENCE
from backend.core.drawing import draw_restricted_zone, draw_tracked_detections, draw_turnstile_zone


def process_video_with_tailgate_detection(
    input_path,
    tracker,
    tailgate_detector,
    progress_callback=None,
    on_violation=None,
    hand_branch=None,
    on_preview=None,
    preview_every=0,
    restricted_monitor=None,
    on_restricted=None,
    scanner_presence=None,
    on_passage=None,
    frame_buffer=None,
    on_passage_sheet=None,
):
    """Tracks people through input_path and detects tailgating at the turnstile zone.

    tracker should be a fresh PersonTracker for this video. tailgate_detector
    is updated (and finalized) in place; read its .events/.violations after
    this returns.

    on_violation, if given, is called as on_violation(frame, index) the moment
    a passage event first becomes a violation (a 2nd distinct person entering
    the zone within the same event) - frame has the tracked boxes and zone
    overlay drawn on it (drawing only happens for this one frame per
    violation, not every frame, since there's no video to render), and index
    is that event's stable position within tailgate_detector.violations once
    it's eventually closed and appended there.

    Tracking/tailgate updates only run every FRAME_SKIP-th frame (config.py).

    hand_branch, if given (core/hand_interaction.py), is fed the scanner area
    of each analysed frame; read its results afterwards.

    on_preview, if given, is called as on_preview(annotated_frame) every
    preview_every-th analysed frame, with boxes/IDs/zone drawn on a copy.

    restricted_monitor (core/restricted_zone.py), if given, is updated on each
    analysed frame; on_restricted(frame, index) is called the moment someone
    first steps into the restricted area, with the zone and boxes drawn on it.

    progress_callback, if given, is called with a float in [0, 1] after each frame.

    Returns the video's length in seconds as read (frame count / fps).
    """
    cap = cv2.VideoCapture(input_path)
    if not cap.isOpened():
        raise IOError(f"Could not open video: {input_path}")

    fps = cap.get(cv2.CAP_PROP_FPS) or 25
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))

    was_violation = False
    passages_seen = 0
    last_tracked = []
    frame_index = 0
    analysed = 0
    try:
        while True:
            ok, frame = cap.read()
            if not ok:
                break

            if frame_index % FRAME_SKIP == 0:
                last_tracked = tracker.track(frame)
                tailgate_detector.update(last_tracked, frame_index / fps)
                if hand_branch is not None:
                    hand_branch.update(frame, frame_index / fps, last_tracked)
                if scanner_presence is not None:
                    scanner_presence.update(last_tracked, frame_index / fps)
                if frame_buffer is not None:
                    frame_buffer.add(frame_index / fps, frame, lambda f: draw_tracked_detections(f, last_tracked))
                if restricted_monitor is not None:
                    for _entry in restricted_monitor.update(last_tracked, frame_index / fps):
                        if on_restricted:
                            shot = frame.copy()
                            draw_tracked_detections(shot, last_tracked)
                            draw_restricted_zone(shot, restricted_monitor.zone)
                            on_restricted(shot, len(restricted_monitor.entries) - 1)
                if on_passage is not None and tailgate_detector.live_passage_count > passages_seen:
                    # A new passage began on this frame: keep a picture of it. Whether it is a
                    # violation is only known after the swipe check.
                    shot = frame.copy()
                    draw_tracked_detections(shot, last_tracked)
                    draw_turnstile_zone(
                        shot, tailgate_detector.zone, tailgate_detector.live_passage_count,
                        tailgate_detector.live_violation_count, False,
                    )
                    for passage_index in range(passages_seen, tailgate_detector.live_passage_count):
                        on_passage(shot, passage_index)
                        if frame_buffer is not None and on_passage_sheet is not None:
                            on_passage_sheet(frame_buffer.snapshot(), passage_index)
                    passages_seen = tailgate_detector.live_passage_count
                analysed += 1

            is_violation = tailgate_detector.current_event_is_violation
            if on_preview and preview_every > 0 and frame_index % FRAME_SKIP == 0 and analysed % preview_every == 0:
                preview = frame.copy()
                draw_tracked_detections(preview, last_tracked)
                draw_turnstile_zone(
                    preview,
                    tailgate_detector.zone,
                    tailgate_detector.live_passage_count,
                    tailgate_detector.live_violation_count,
                    is_violation,
                )
                if restricted_monitor is not None:
                    draw_restricted_zone(preview, restricted_monitor.zone)
                if hand_branch is not None:
                    # Scanner area (cyan) and any detected hands (magenta) - so you can see what the hand branch sees.
                    for rx1, ry1, rx2, ry2 in hand_branch.rois:
                        cv2.rectangle(preview, (rx1, ry1), (rx2, ry2), (255, 255, 0), 2)
                    if hand_branch.last_touching is not None:
                        cv2.putText(preview, "TOUCH" if hand_branch.last_touching else "no touch",
                                    (hand_branch.rois[0][0], max(hand_branch.rois[0][1] - 8, 12)),
                                    cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 255, 0) if hand_branch.last_touching else (0, 0, 255), 2)
                    for (hx1, hy1, hx2, hy2), conf in hand_branch.last_candidates:
                        counted = conf >= HAND_MIN_CONFIDENCE
                        colour = (255, 0, 255) if counted else (0, 255, 255)  # magenta = counted, yellow = too weak
                        cv2.rectangle(preview, (int(hx1), int(hy1)), (int(hx2), int(hy2)), colour, 2)
                        cv2.putText(preview, f"hand {conf:.2f}", (int(hx1), max(int(hy1) - 4, 10)),
                                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, colour, 1)
                on_preview(preview)

            if on_violation and is_violation and not was_violation:
                draw_tracked_detections(frame, last_tracked)
                draw_turnstile_zone(
                    frame,
                    tailgate_detector.zone,
                    tailgate_detector.live_passage_count,
                    tailgate_detector.live_violation_count,
                    is_violation,
                )
                on_violation(frame.copy(), len(tailgate_detector.violations))
            was_violation = is_violation

            frame_index += 1
            if progress_callback and total_frames:
                progress_callback(min(frame_index / total_frames, 1.0))
    finally:
        cap.release()

    tailgate_detector.finalize()
    if hand_branch is not None:
        hand_branch.finalize()
    return frame_index / fps
