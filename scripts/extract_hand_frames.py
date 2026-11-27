"""Step 1 of fine-tuning the hand detector: cut the reader area (SCANNER_ROI plus
HAND_SEARCH_MARGIN_PIXELS - the same region the detector looks at) out of a
video as JPEGs, keeping only moments where something is moving there.

    venv\\Scripts\\python -m scripts.extract_hand_frames VIDEO [--every 0.5] [--out DIR]
                                                         [--roi-index 0] [--motion 6.0]

Files are named <video stem>_<seconds>.jpg under <out>/unlabeled/ (seconds
into the video, so the clock time is start + seconds).
"""

import argparse
from pathlib import Path

import cv2
import numpy as np

from backend.config import HAND_SEARCH_MARGIN_PIXELS, SCANNER_ROIS, STORAGE_DIR


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("video")
    parser.add_argument("--out", default=str(STORAGE_DIR / "hand_frames"))
    parser.add_argument("--every", type=float, default=0.5, help="seconds between sampled frames")
    parser.add_argument("--roi-index", type=int, default=0, help="which SCANNER_ROI area (0 = first)")
    parser.add_argument("--motion", type=float, default=6.0, help="min mean pixel change vs previous sample to keep")
    args = parser.parse_args()

    if not SCANNER_ROIS:
        raise SystemExit("Set SCANNER_ROI in .env first.")
    x1, y1, x2, y2 = SCANNER_ROIS[args.roi_index]
    m = HAND_SEARCH_MARGIN_PIXELS

    path = Path(args.video)
    out = Path(args.out) / "unlabeled"
    out.mkdir(parents=True, exist_ok=True)

    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise SystemExit(f"Could not open {path}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 25
    step = max(1, round(args.every * fps))

    index, saved, previous = 0, 0, None
    while True:
        if index % step:
            if not cap.grab():
                break
            index += 1
            continue
        ok, frame = cap.read()
        if not ok:
            break
        height, width = frame.shape[:2]
        crop = frame[max(0, y1 - m):min(height, y2 + m), max(0, x1 - m):min(width, x2 + m)]
        grey = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        if previous is not None and previous.shape == grey.shape:
            if float(np.mean(cv2.absdiff(grey, previous))) >= args.motion:
                cv2.imwrite(str(out / f"{path.stem}_{index / fps:08.1f}.jpg"), crop)
                saved += 1
        previous = grey
        index += 1

    cap.release()
    print(f"Saved {saved} crops to {out}")


if __name__ == "__main__":
    main()
