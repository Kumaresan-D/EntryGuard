"""Step 1 of training the "touching the scanner" classifier: cut the scanner
area (SCANNER_ROI in .env) out of NVR videos as small JPEGs.

    venv\\Scripts\\python -m scripts.extract_scanner_crops VIDEO [VIDEO ...] [--out DIR] [--every 0.5]
                                                           [--auto-label]

Without --auto-label every crop goes to <out>/unlabeled/ for you to sort by
hand into touching/ and not_touching/. With --auto-label (needs MONGO_URI and
a video start time in the file name) crops within +-1 s of a check-in/out at
the configured devices go to touching/ and crops more than 5 s from any swipe
go to not_touching/; everything in between is skipped. These labels are
ROUGH - clocks drift and not every touch is a swipe - so look through both
folders and fix mistakes before training.
"""

import argparse
from datetime import timedelta
from pathlib import Path

import cv2

from backend.config import SCANNER_ROI, STORAGE_DIR, VIDEO_TIME_OFFSET_SECONDS
from backend.core.video_time import parse_video_start


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("videos", nargs="+")
    parser.add_argument("--out", default=str(STORAGE_DIR / "hand_dataset"))
    parser.add_argument("--every", type=float, default=0.5, help="seconds between crops")
    parser.add_argument("--auto-label", action="store_true")
    args = parser.parse_args()

    if not SCANNER_ROI:
        raise SystemExit('Set SCANNER_ROI="x1,y1,x2,y2" in .env first (the scanner area in video pixels).')

    out = Path(args.out)
    swipe_fetch = None
    if args.auto_label:
        from backend.services.attendance_service import fetch_swipes

        swipe_fetch = fetch_swipes

    x1, y1, x2, y2 = SCANNER_ROI
    for video in args.videos:
        path = Path(video)
        start = parse_video_start(path.name)
        swipes = []
        cap = cv2.VideoCapture(str(path))
        if not cap.isOpened():
            print(f"Could not open {path}")
            continue
        fps = cap.get(cv2.CAP_PROP_FPS) or 25
        total_seconds = cap.get(cv2.CAP_PROP_FRAME_COUNT) / fps

        if swipe_fetch:
            if start is None:
                print(f"{path.name}: no start time in the file name, cannot auto-label - saving as unlabeled")
            else:
                offset = start + timedelta(seconds=VIDEO_TIME_OFFSET_SECONDS)
                swipes = swipe_fetch(offset, offset + timedelta(seconds=total_seconds)) or []

        step = max(1, int(round(args.every * fps)))
        saved = 0
        frame_index = 0
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            if frame_index % step == 0:
                t = frame_index / fps
                label = "unlabeled"
                if swipe_fetch and start is not None:
                    when = start + timedelta(seconds=VIDEO_TIME_OFFSET_SECONDS + t)
                    nearest = min((abs((s.time - when).total_seconds()) for s in swipes), default=None)
                    if nearest is not None and nearest <= 1.0:
                        label = "touching"
                    elif nearest is None or nearest > 5.0:
                        label = "not_touching"
                    else:
                        label = None  # ambiguous - skip
                if label:
                    folder = out / label
                    folder.mkdir(parents=True, exist_ok=True)
                    cv2.imwrite(str(folder / f"{path.stem}_{t:08.2f}.jpg"), frame[y1:y2, x1:x2])
                    saved += 1
            frame_index += 1
        cap.release()
        print(f"{path.name}: saved {saved} crop(s) under {out}")


if __name__ == "__main__":
    main()
