"""Run the whole pipeline on one video in this process (no API, no Celery worker
needed) and print what it found: passages, violations, restricted-area crossings.

    venv\\Scripts\\python -m scripts.run_local "C:\\path\\to\\video.mp4"
    venv\\Scripts\\python -m scripts.run_local video.mp4 --start 2026-10-28T13:30:00

--start is the video's real start time (ISO); without it swipes are not matched.
--zone "x1,y1,x2,y2,..." overrides the turnstile zone (default: the Streamlit default).
Details land in logs/entryguard-<date>.log as usual.
"""

import argparse
import json
import logging

from backend.config import DEFAULT_CONFIDENCE_THRESHOLD, DEFAULT_EVENT_GAP_SECONDS, LOG_DIR
from backend.logging_setup import add_file_handler
import cv2

from backend.worker.tasks import attendance_check_task, process_video_task

DEFAULT_ZONE = "628,539,817,556,833,706,633,728"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("video_path")
    parser.add_argument("--start", default=None, help="video start time, ISO e.g. 2026-10-28T13:30:00")
    parser.add_argument("--zone", default=DEFAULT_ZONE)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    add_file_handler(logging.getLogger("backend"))

    values = [float(v) for v in args.zone.split(",")]
    zone = tuple(zip(values[0::2], values[1::2]))

    # The worker hands the attendance task the FULL passages (including who stood at the
    # scanner); the task's returned result drops that bulk. Capture what it would be sent.
    captured = {}
    attendance_check_task.apply_async = lambda args=None, **kwargs: captured.update(args=args)

    # .apply() runs the Celery task right here, synchronously.
    outcome = process_video_task.apply(
        args=[args.video_path, zone, DEFAULT_CONFIDENCE_THRESHOLD, DEFAULT_EVENT_GAP_SECONDS, args.start]
    )
    if outcome.failed():
        raise SystemExit(f"Job failed: {outcome.result!r}")
    result = outcome.result

    start = args.start or result.get("video_start")
    print(f"Video start time used: {start}")
    if start and result.get("attendance") == "pending":
        # The attendance task is normally run by a worker; run it here so this script
        # prints the final judgment (swipes matched, who badged, tailgating).
        cap = cv2.VideoCapture(args.video_path)
        seconds = cap.get(cv2.CAP_PROP_FRAME_COUNT) / (cap.get(cv2.CAP_PROP_FPS) or 25)
        cap.release()
        final = attendance_check_task.apply(
            args=captured.get("args") or [result["passages"], start, seconds],
            task_id=f"{outcome.id}-attendance",  # the worker uses this id; screenshots are keyed by it
        )
        if final.failed():
            print(f"Attendance check failed: {final.result!r}")
        else:
            result = {**result, **final.result}

    print("\n=== RESULT ===")
    for key in ("passage_count", "violation_count", "check_in_count", "check_out_count", "direction_unknown_count"):
        print(f"{key}: {result.get(key)}")
    print("\nRestricted-area crossings:")
    for entry in result.get("restricted_entries") or []:
        minutes, seconds = divmod(entry["time"], 60)
        print(f"  {int(minutes):02d}:{seconds:05.2f}  person #{entry['track_id']}")
    if not result.get("restricted_entries"):
        print("  none")
    print("\nPassages:")
    for i, passage in enumerate(result.get("passages") or []):
        print(f"  {i}: {passage.get('status')} - {passage.get('reason')}")
        for ev in passage.get("evidence") or []:
            print(f"       swipe {ev['log_type'].upper()} {ev['swipe_time']}s: puncher #{ev['puncher']}, {ev.get('distance_to_scanner')}px from scanner, crossed {ev['crossers']}")
    print(f"\nFull log: {LOG_DIR}")
    print(json.dumps({k: result[k] for k in ("attendance",) if k in result}))


if __name__ == "__main__":
    main()
