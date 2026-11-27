"""Convert a Roboflow "YOLOv4 PyTorch" hand export (e.g. EgoHands) to a YOLO dataset.

    venv\\Scripts\\python -m scripts.convert_roboflow_hands "EgoHands Public.v1i.yolov4pytorch" [--out storage\\hand_dataset]

The export has train/ valid/ test/ folders, each with images and an
_annotations.txt whose lines read `image.jpg x1,y1,x2,y2,class ...` (pixels).
This writes images/ + labels/ (YOLO txt, normalised) and hand.yaml with ONE
class, "hand" - EgoHands' four classes (my/your left/right) are merged, since
the scanner only needs to know a hand is there.
"""

import argparse
import shutil
from pathlib import Path

import cv2

from backend.config import STORAGE_DIR

SPLITS = {"train": "train", "valid": "val", "test": "test"}


def convert_split(src: Path, out: Path, split: str) -> tuple[int, int]:
    images_out = out / "images" / split
    labels_out = out / "labels" / split
    images_out.mkdir(parents=True, exist_ok=True)
    labels_out.mkdir(parents=True, exist_ok=True)

    images = boxes_total = 0
    for line in (src / "_annotations.txt").read_text().splitlines():
        parts = line.split()
        if not parts:
            continue
        name, boxes = parts[0], parts[1:]
        image_path = src / name
        image = cv2.imread(str(image_path))
        if image is None:
            continue
        height, width = image.shape[:2]

        rows = []
        for box in boxes:
            x1, y1, x2, y2, _cls = (float(v) for v in box.split(","))
            x1, x2 = max(0.0, x1), min(float(width), x2)
            y1, y2 = max(0.0, y1), min(float(height), y2)
            if x2 <= x1 or y2 <= y1:
                continue
            rows.append(
                f"0 {(x1 + x2) / 2 / width:.6f} {(y1 + y2) / 2 / height:.6f} "
                f"{(x2 - x1) / width:.6f} {(y2 - y1) / height:.6f}"
            )

        shutil.copy2(image_path, images_out / name)
        (labels_out / f"{Path(name).stem}.txt").write_text("\n".join(rows))
        images += 1
        boxes_total += len(rows)
    return images, boxes_total


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("source", help="the Roboflow export folder")
    parser.add_argument("--out", default=str(STORAGE_DIR / "hand_dataset"))
    args = parser.parse_args()

    source, out = Path(args.source), Path(args.out)
    for src_name, split in SPLITS.items():
        if not (source / src_name / "_annotations.txt").is_file():
            continue
        images, boxes = convert_split(source / src_name, out, split)
        print(f"{split}: {images} images, {boxes} hand boxes")

    (out / "hand.yaml").write_text(
        f"path: {out.resolve().as_posix()}\ntrain: images/train\nval: images/val\ntest: images/test\nnames:\n  0: hand\n"
    )
    print("Dataset yaml:", out / "hand.yaml")


if __name__ == "__main__":
    main()
