"""Fine-tune every EntryGuard model in one go, the same way each time.

    venv\\Scripts\\python -m scripts.finetune_all [--steps hand,classifier,person] [--epochs 50]
                                                [--classifier-data DIR] [--person-data person.yaml]

Steps (all by default; steps whose data is missing are skipped, not failed):
  hand        EgoHands export -> YOLO dataset (if not converted yet) -> train the hand detector
  classifier  touching / not_touching crops (newest storage/hand_dataset_v*/ unless --classifier-data)
  person      fine-tune the YOLO person detector; needs --person-data, an Ultralytics
              detection yaml with a 'person' class labelled on frames of YOUR cameras

Each best.pt is copied to models/ (hand_detector.pt, hand_classifier.pt,
person_detector.pt) and the .env lines to use it are printed - .env is not edited.
"""

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

from backend.config import STORAGE_DIR

ROOT = Path(__file__).resolve().parent.parent
MODELS_DIR = ROOT / "models"
EGOHANDS_DIR = ROOT / "EgoHands Public.v1i.yolov4pytorch"


def _train(model: str, data: str, epochs: int, imgsz: int, name: str):
    from ultralytics import YOLO

    results = YOLO(model).train(
        data=data, epochs=epochs, imgsz=imgsz, project=str(STORAGE_DIR / "hand_runs"), name=name
    )
    return Path(results.save_dir) / "weights" / "best.pt"


def _publish(best: Path, target: str) -> Path:
    MODELS_DIR.mkdir(exist_ok=True)
    dest = MODELS_DIR / target
    shutil.copy2(best, dest)
    return dest


def step_hand(epochs: int) -> list[str]:
    yaml_path = STORAGE_DIR / "hand_dataset" / "hand.yaml"
    if not yaml_path.exists():
        if not EGOHANDS_DIR.exists():
            print("[hand] skipped: no hand dataset and no EgoHands export found")
            return []
        subprocess.run(
            [sys.executable, "-m", "scripts.convert_roboflow_hands", str(EGOHANDS_DIR)], cwd=ROOT, check=True
        )
    best = _train("yolo26n.pt", str(yaml_path), epochs, 640, "hand_detector")
    dest = _publish(best, "hand_detector.pt")
    return ["HAND_BACKEND=yolo", f"HAND_MODEL_PATH={dest.relative_to(ROOT)}"]


def step_classifier(epochs: int, data: str | None) -> list[str]:
    if data is None:
        candidates = sorted(STORAGE_DIR.glob("hand_dataset_v*"), key=lambda p: p.stat().st_mtime)
        data = str(candidates[-1]) if candidates else None
    if not data or not (Path(data) / "train" / "touching").exists():
        print("[classifier] skipped: no dataset with train/touching - run scripts.extract_scanner_crops and sort the crops")
        return []
    best = _train("yolo26n-cls.pt", data, min(epochs, 30), 224, "hand_classifier")
    dest = _publish(best, "hand_classifier.pt")
    return ["HAND_BACKEND=classifier", f"HAND_MODEL_PATH={dest.relative_to(ROOT)}"]


def step_person(epochs: int, data: str | None) -> list[str]:
    if not data or not Path(data).exists():
        print("[person] skipped: pass --person-data <yaml> with labelled frames from your cameras")
        return []
    best = _train("yolov8s.pt", data, epochs, 640, "person_detector")
    dest = _publish(best, "person_detector.pt")
    print("[person] to use it, set BASE_MODEL_PATH in backend/config.py to", dest,
          "and re-run scripts.export_model (delete the old *_openvino_model/ first).")
    return []


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--steps", default="hand,classifier,person")
    parser.add_argument("--epochs", type=int, default=50)
    parser.add_argument("--classifier-data")
    parser.add_argument("--person-data")
    args = parser.parse_args()

    steps = [s.strip() for s in args.steps.split(",")]
    env_lines: list[str] = []
    for step in steps:
        print(f"\n=== {step} ===")
        if step == "hand":
            env_lines += [f"# hand detector: {l}" for l in step_hand(args.epochs)]
        elif step == "classifier":
            env_lines += [f"# classifier: {l}" for l in step_classifier(args.epochs, args.classifier_data)]
        elif step == "person":
            step_person(args.epochs, args.person_data)
        else:
            print(f"unknown step {step!r}")

    print("\nDone. Weights are in", MODELS_DIR)
    print("HAND_BACKEND takes ONE value - pick the line set you want in .env (and SCANNER_ROI):")
    print("\n".join(env_lines) or "(nothing trained)")
    print("Check mAP / confusion matrices under", STORAGE_DIR / "hand_runs", "before switching over.")


if __name__ == "__main__":
    main()
