"""Step 2: train the "touching the scanner" classifier on sorted crops.

    venv\\Scripts\\python -m scripts.train_hand_classifier [--data DIR] [--epochs 30] [--model yolo26n-cls.pt]

DIR must contain train/ and val/ folders, each with touching/ and
not_touching/ subfolders of crops (scripts/extract_scanner_crops.py makes the
crops; split them into train/val by DAY or by PERSON, not at random - frames
from one swipe look almost identical, and a random split would make the score
look better than it is).

Small crops and a nano model are light enough for the CPU; a free GPU runtime
(e.g. Colab) just makes it quicker. When it finishes, set in .env:

    HAND_MODEL_PATH=<path printed at the end>
    SCANNER_ROI=x1,y1,x2,y2
"""

import argparse

from backend.config import STORAGE_DIR


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data", default=str(STORAGE_DIR / "hand_dataset"))
    parser.add_argument("--epochs", type=int, default=30)
    parser.add_argument("--model", default="yolo26n-cls.pt")
    parser.add_argument("--imgsz", type=int, default=224)
    args = parser.parse_args()

    from ultralytics import YOLO

    model = YOLO(args.model)
    results = model.train(data=args.data, epochs=args.epochs, imgsz=args.imgsz, project=str(STORAGE_DIR / "hand_runs"))
    print()
    print("Best weights:", results.save_dir / "weights" / "best.pt")
    print("Check the confusion matrix and val accuracy in", results.save_dir, "before relying on it.")


if __name__ == "__main__":
    main()
