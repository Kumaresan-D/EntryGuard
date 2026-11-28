"""Adds multi-frame identity tracking on top of a PersonDetector's YOLO model.

Uses Ultralytics' bundled ByteTrack so the same person keeps the same ID
across frames, which line-crossing counting depends on.
"""

from backend.config import DUPLICATE_BOX_IOU, DUPLICATE_BOX_MAX_CONFIDENCE, PERSON_CLASS_ID, TRACK_NMS_IOU


class PersonTracker:
    """Wraps a PersonDetector's model with tracking, scoped to a single video.

    Create a fresh instance per video: the first call to track() starts new
    ByteTrack state (persist=False), and every call after that continues it
    (persist=True), so IDs don't leak in from a previous video processed by
    the same underlying model.
    """

    def __init__(self, detector):
        self.detector = detector
        self._started = False

    def track(self, frame):
        """Returns a list of (x1, y1, x2, y2, confidence, track_id) for tracked people."""
        results = self.detector.model.track(
            frame,
            classes=[PERSON_CLASS_ID],
            conf=self.detector.confidence_threshold,
            iou=TRACK_NMS_IOU,
            persist=self._started,
            tracker="bytetrack.yaml",
            verbose=False,
        )[0]
        self._started = True

        boxes = results.boxes
        if boxes.id is None:
            return []

        tracked = []
        for box, track_id in zip(boxes, boxes.id):
            x1, y1, x2, y2 = box.xyxy[0].tolist()
            confidence = float(box.conf[0])
            tracked.append((int(x1), int(y1), int(x2), int(y2), confidence, int(track_id)))
        return _drop_duplicates(tracked)


def _iou(a, b):
    ix = max(0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def _drop_duplicates(tracked):
    """One person sometimes gets a second, weaker box with its own track ID (so one person looks
    like two). A weak box that nearly coincides with a stronger one (same size, same place) is
    that duplicate and is dropped. Two real people, even one right behind the other, differ in
    size or position, so they stay."""
    keep = []
    for det in sorted(tracked, key=lambda d: -d[4]):
        if det[4] < DUPLICATE_BOX_MAX_CONFIDENCE and any(_iou(det, k) >= DUPLICATE_BOX_IOU for k in keep):
            continue
        keep.append(det)
    return keep
