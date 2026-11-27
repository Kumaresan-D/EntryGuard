"""Hand branch: is a hand at the scanner?

Only the scanner area (config.SCANNER_ROI, plus a margin) is looked at, never
the whole frame. By default MediaPipe's Hand Landmarker finds hands (21
landmarks each) and a hand counts as "at the scanner" when a fingertip or its
palm is inside the scanner area; alternatively a small trained classifier
(scripts/train_hand_classifier.py, HAND_BACKEND=classifier) says touching or
not. InteractionTracker turns either stream into interactions: present for at
least HAND_MIN_FRAMES in a row, ended by the hand withdrawing. Each passage is
then labelled likely / none / unknown.
"""

import logging
from pathlib import Path

import numpy as np

from backend.config import (
    HAND_CLASSIFIER_CROP,
    HAND_DETECTION_CONFIDENCE,
    HAND_LANDMARKER_PATH,
    HAND_LANDMARKER_URL,
    HAND_MIN_CONFIDENCE,
    HAND_MIN_FRAMES,
    HAND_MODEL_PATH,
    HAND_SEARCH_MARGIN_PIXELS,
    HAND_TOUCH_CLASS,
    HAND_YOLO_CLASS,
    SCANNER_ROI,
    SCANNER_ROIS,
)
from backend.core.rule_engine import HAND_LIKELY, HAND_NONE, HAND_UNKNOWN

logger = logging.getLogger(__name__)

PREVIEW_CANDIDATE_CONFIDENCE = 0.2  # weakest hand candidate the live preview will show


class InteractionTracker:
    """Turns per-frame touch readings into interaction intervals (the A3 step).

    A reading is True (touching), False (not touching) or None (the
    classifier wasn't sure). A touch only counts as an interaction once it
    lasted min_frames readings in a row; it ends when the hand withdraws."""

    def __init__(self, min_frames=HAND_MIN_FRAMES):
        self.min_frames = min_frames
        self.interactions = []  # (start_time, end_time)
        self.confident_times = []  # times at which the classifier gave a sure answer
        self._run_start = None
        self._run_length = 0
        self._last_touch_time = None

    def update(self, time_seconds, touching):
        if touching is not None:
            self.confident_times.append(time_seconds)

        if touching:
            if self._run_start is None:
                self._run_start = time_seconds
            self._run_length += 1
            self._last_touch_time = time_seconds
        elif touching is False:
            self._close_run()

    def finalize(self):
        self._close_run()

    def _close_run(self):
        if self._run_start is not None and self._run_length >= self.min_frames:
            self.interactions.append((self._run_start, self._last_touch_time))
            logger.info(
                "scanner touch from %.1fs to %.1fs (%d readings)", self._run_start, self._last_touch_time, self._run_length
            )
        self._run_start = None
        self._run_length = 0

    def result_between(self, start, end):
        """likely / none / unknown for a time window (video seconds)."""
        if any(s <= end and e >= start for s, e in self.interactions):
            return HAND_LIKELY
        if any(start <= t <= end for t in self.confident_times):
            return HAND_NONE
        return HAND_UNKNOWN


class HandTouchClassifier:
    """Wraps the trained Ultralytics classification model."""

    def __init__(self, model_path=HAND_MODEL_PATH, roi=SCANNER_ROI, touch_class=HAND_TOUCH_CLASS):
        from ultralytics import YOLO

        self.model = YOLO(model_path)
        self.last_candidates = []  # [(box, confidence)] from the latest call, incl. below-threshold ones
        self.roi = roi
        self.touch_class = touch_class

    def crop(self, frame):
        x1, y1, x2, y2 = HAND_CLASSIFIER_CROP or self.roi
        return frame[max(y1, 0):y2, max(x1, 0):x2]

    def is_touching(self, frame):
        """True / False, or None when the model is not confident enough to say."""
        crop = self.crop(frame)
        if crop.size == 0:
            return None
        probs = self.model(crop, verbose=False)[0].probs
        top_name = self.model.names[int(probs.top1)]
        if float(probs.top1conf) < HAND_MIN_CONFIDENCE:
            return None
        return top_name == self.touch_class


# MediaPipe hand landmark indices: thumb tip, index/middle/ring/pinky tips, and
# the wrist + four finger bases that make up the palm.
_FINGERTIPS = (4, 8, 12, 16, 20)
_PALM = (0, 5, 9, 13, 17)


def hand_key_points(landmarks_px):
    """Points that decide whether a hand is "at" the scanner: the five
    fingertips and the palm centre. landmarks_px is 21 (x, y) in frame pixels."""
    palm_x = sum(landmarks_px[i][0] for i in _PALM) / len(_PALM)
    palm_y = sum(landmarks_px[i][1] for i in _PALM) / len(_PALM)
    return [landmarks_px[i] for i in _FINGERTIPS] + [(palm_x, palm_y)]


def hand_in_roi(landmarks_px, roi):
    """True when any key point of the hand lies inside the scanner area."""
    x1, y1, x2, y2 = roi
    return any(x1 <= x <= x2 and y1 <= y <= y2 for x, y in hand_key_points(landmarks_px))


def _download(url, path):
    import urllib.request

    path.parent.mkdir(parents=True, exist_ok=True)
    urllib.request.urlretrieve(url, str(path) + ".part")
    Path(str(path) + ".part").replace(path)


class HandLandmarkDetector:
    """MediaPipe Hand Landmarker (21 landmarks per hand), no training needed.

    Looks for hands in the scanner area grown by a margin (so approaching
    hands are seen), then says whether any hand has a fingertip or its palm
    inside the scanner area itself."""

    def __init__(self, roi=SCANNER_ROI, model_path=HAND_LANDMARKER_PATH, margin=HAND_SEARCH_MARGIN_PIXELS):
        import mediapipe as mp
        from mediapipe.tasks import python as mp_python
        from mediapipe.tasks.python import vision

        if not Path(model_path).is_file():
            _download(HAND_LANDMARKER_URL, Path(model_path))

        self._mp = mp
        self.roi = roi
        self.margin = margin
        options = vision.HandLandmarkerOptions(
            base_options=mp_python.BaseOptions(model_asset_path=str(model_path)),
            running_mode=vision.RunningMode.IMAGE,
            num_hands=2,
            min_hand_detection_confidence=HAND_DETECTION_CONFIDENCE,
            min_hand_presence_confidence=HAND_DETECTION_CONFIDENCE,
        )
        self.landmarker = vision.HandLandmarker.create_from_options(options)

    def search_region(self, frame_shape):
        height, width = frame_shape[:2]
        x1, y1, x2, y2 = self.roi
        m = self.margin
        return max(0, x1 - m), max(0, y1 - m), min(width, x2 + m), min(height, y2 + m)

    def hands(self, frame):
        """Every detected hand as 21 (x, y) landmarks in full-frame pixels."""
        sx1, sy1, sx2, sy2 = self.search_region(frame.shape)
        crop = frame[sy1:sy2, sx1:sx2]
        if crop.size == 0:
            return []
        rgb = np.ascontiguousarray(crop[:, :, ::-1])
        image = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=rgb)
        result = self.landmarker.detect(image)
        width, height = sx2 - sx1, sy2 - sy1
        return [[(sx1 + lm.x * width, sy1 + lm.y * height) for lm in hand] for hand in result.hand_landmarks]

    def is_touching(self, frame):
        """True if a hand is at the scanner, False if not (including no hand
        at all). Never None: MediaPipe either found a hand or it didn't."""
        return any(hand_in_roi(hand, self.roi) for hand in self.hands(frame))


class HandYoloDetector:
    """YOLO26 hand detector (trained with scripts/train_hand_detector.py).

    Runs on the scanner area grown by a margin and says a hand is at the
    scanner when a detected hand box overlaps the scanner area. Like the
    MediaPipe backend it answers True / False, never None."""

    def __init__(self, model_path=HAND_MODEL_PATH, roi=SCANNER_ROI, margin=HAND_SEARCH_MARGIN_PIXELS,
                 min_confidence=HAND_MIN_CONFIDENCE, hand_class=HAND_YOLO_CLASS):
        from ultralytics import YOLO

        self.model = YOLO(model_path)
        self.last_candidates = []  # [(box, confidence)] from the latest call, incl. below-threshold ones
        self.roi = roi
        self.margin = margin
        self.min_confidence = min_confidence
        self.class_ids = None
        if hand_class:
            self.class_ids = [i for i, name in self.model.names.items() if name == hand_class]
            if not self.class_ids:
                raise ValueError(f"model has no class named {hand_class!r}: {list(self.model.names.values())}")

    def search_region(self, frame_shape):
        height, width = frame_shape[:2]
        x1, y1, x2, y2 = self.roi
        m = self.margin
        return max(0, x1 - m), max(0, y1 - m), min(width, x2 + m), min(height, y2 + m)

    def hand_boxes(self, frame):
        """Detected hand boxes (x1, y1, x2, y2) in full-frame pixels."""
        sx1, sy1, sx2, sy2 = self.search_region(frame.shape)
        crop = frame[sy1:sy2, sx1:sx2]
        if crop.size == 0:
            return []
        # One low-floor run: the weak candidates are kept for the live preview
        # (so you can see near-misses), only those >= min_confidence count.
        result = self.model(crop, conf=min(self.min_confidence, PREVIEW_CANDIDATE_CONFIDENCE),
                            classes=self.class_ids, verbose=False)[0]
        self.last_candidates = [
            ((bx1 + sx1, by1 + sy1, bx2 + sx1, by2 + sy1), conf)
            for (bx1, by1, bx2, by2), conf in zip(result.boxes.xyxy.tolist(), result.boxes.conf.tolist())
        ]
        return [box for box, conf in self.last_candidates if conf >= self.min_confidence]

    def is_touching(self, frame):
        x1, y1, x2, y2 = self.roi
        return any(bx1 < x2 and bx2 > x1 and by1 < y2 and by2 > y1 for bx1, by1, bx2, by2 in self.hand_boxes(frame))


class HandBranch:
    """Glue the video loop calls once per analysed frame. Holds one detector
    per scanner area (e.g. the entry-side and exit-side readers); a hand at
    any of them counts."""

    def __init__(self, detectors, rois=None, margin=HAND_SEARCH_MARGIN_PIXELS):
        self.detectors = list(detectors)
        self.rois = list(rois) if rois is not None else [d.roi for d in self.detectors]
        # Anyone within a (grown) scanner area can bring a hand to it.
        self.near_regions = [(x1 - margin, y1 - margin, x2 + margin, y2 + margin) for x1, y1, x2, y2 in self.rois]
        self.tracker = InteractionTracker()
        self.last_touching = None  # latest reading (True/False/None) for the live preview
        self.last_candidates = []  # [(box, confidence, counted)] for the preview
        self.last_boxes = []  # hand boxes from the latest analysed frame (YOLO backend only; for the live preview)
        # Per-person readings, so a touch is tied to the tracked person who made it:
        # track_id -> [(video_time, touched)] for frames where that person was near a scanner.
        self.readings_by_track = {}

    @staticmethod
    def _overlap_area(box, region):
        bx1, by1, bx2, by2 = box[:4]
        x1, y1, x2, y2 = region
        return max(0.0, min(bx2, x2) - max(bx1, x1)) * max(0.0, min(by2, y2) - max(by1, y1))

    @staticmethod
    def _overlaps(box, region):
        bx1, by1, bx2, by2 = box[:4]
        x1, y1, x2, y2 = region
        return bx1 < x2 and bx2 > x1 and by1 < y2 and by2 > y1

    def update(self, frame, time_seconds, tracked):
        self.last_boxes = []
        self.last_candidates = []
        touching = False
        searched = False
        for detector, roi, near in zip(self.detectors, self.rois, self.near_regions):
            # Only pay for hand detection when a tracked person is near this scanner.
            if not any(self._overlaps(t, near) for t in tracked):
                continue
            searched = True
            if hasattr(detector, "hand_boxes"):
                boxes = detector.hand_boxes(frame)
                self.last_boxes.extend(boxes)
                self.last_candidates.extend(getattr(detector, "last_candidates", []))
                touching = touching or any(self._overlaps(b, roi) for b in boxes)
            else:
                touching = touching or detector.is_touching(frame)
        self.last_touching = touching if searched else None
        self.tracker.update(time_seconds, touching if searched else False)
        if searched:
            self._record_people(time_seconds, tracked, bool(touching))

    def _record_people(self, time_seconds, tracked, touching):
        """Give each person near a scanner a reading for this frame. When a
        hand is at the scanner it is credited to the person overlapping the
        scanner area the most; everyone else near it is read as "not touching"."""
        nearby = [t for t in tracked if any(self._overlaps(t, near) for near in self.near_regions)]
        owner = None
        if touching and nearby:
            owner = max(
                nearby, key=lambda t: max(self._overlap_area(t, roi) for roi in self.rois)
            )
        for person in nearby:
            self.readings_by_track.setdefault(int(person[5]), []).append((time_seconds, person is owner))

    def finalize(self):
        self.tracker.finalize()

    def result_between(self, start, end):
        return self.tracker.result_between(start, end)

    def person_result(self, track_id, start, end):
        """likely / none / unknown for one tracked person over a time window:
        likely = they touched the scanner for HAND_MIN_FRAMES readings; none =
        seen near it that long without touching; unknown = seen too little."""
        frames = [touched for t, touched in self.readings_by_track.get(int(track_id), []) if start <= t <= end]
        if sum(frames) >= HAND_MIN_FRAMES:
            return HAND_LIKELY
        if len(frames) >= HAND_MIN_FRAMES:
            return HAND_NONE
        return HAND_UNKNOWN


def build_hand_branch():
    """A HandBranch if a scanner area is configured, else None. A detector
    that can't start (no model file and no network, mediapipe missing, ...)
    switches the branch off with a warning rather than failing the job."""
    from backend.config import HAND_BACKEND, HAND_ENABLED

    if not HAND_ENABLED:
        return None
    try:
        detectors = []
        for roi in SCANNER_ROIS:  # one detector per reader (entry side, exit side, ...)
            if HAND_BACKEND == "yolo":
                detectors.append(HandYoloDetector(roi=roi))
            elif HAND_BACKEND == "classifier":
                detectors.append(HandTouchClassifier(roi=roi))
            else:
                detectors.append(HandLandmarkDetector(roi=roi))
    except Exception as exc:
        logger.warning("Hand branch disabled - detector could not start: %s", exc)
        return None
    return HandBranch(detectors)
