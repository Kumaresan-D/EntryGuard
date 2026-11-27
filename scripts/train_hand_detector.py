"""Train the YOLO26 hand detector (HAND_BACKEND=yolo).

    venv\\Scripts\\python -m scripts.train_hand_detector --data path\\to\\hand.yaml [--epochs 50] [--model yolo26n.pt]

--data is a standard Ultralytics detection dataset yaml with one class named
"hand" (images + YOLO txt labels, train/val split by DAY or PERSON, not at
random). Label frames of your own camera (the scanner area) - a public hand
dataset (e.g. from Roboflow Universe) helps as a starting point, but frames
from your camera matter most. Nano size is light enough for the CPU; a free GPU
runtime just makes it quicker. When it finishes, set in .env:

    HAND_BACKEND=yolo
    HAND_MODEL_PATH=<path printed at the end>
    SCANNER_ROI=x1,y1,x2,y2
"""

import argparse

from backend.config import STORAGE_DIR


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data", required=True, help="dataset yaml with a 'hand' class")
    parser.add_argument("--epochs", type=int, default=50)
    parser.add_argument("--model", default="yolo26n.pt")
    parser.add_argument("--imgsz", type=int, default=640)
    args = parser.parse_args()

    from ultralytics import YOLO

    model = YOLO(args.model)
    results = model.train(data=args.data, epochs=args.epochs, imgsz=args.imgsz, project=str(STORAGE_DIR / "hand_runs"))
    print()
    print("Best weights:", results.save_dir / "weights" / "best.pt")
    print("Check mAP and the confusion matrix in", results.save_dir, "before relying on it.")


if __name__ == "__main__":
    main()
