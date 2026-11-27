"""Who is standing at the scanner, and when.

Recorded every analysed frame for every tracked person near a scanner area, so
that once a swipe time is known (attendance task) we can tell who badged: the
person nearest the scanner at that moment.
"""


class ScannerPresence:
    def __init__(self, rois, margin):
        self.rois = list(rois)
        self.margin = margin
        self.samples = {}  # track_id -> [(video_time, distance_to_scanner_centre, foot_x, foot_y)]
        self.last_seen = {}  # track_id -> last video time seen anywhere in the frame

    def update(self, tracked_detections, time_seconds):
        for x1, y1, x2, y2, _confidence, track_id in tracked_detections:
            self.last_seen[int(track_id)] = time_seconds
            # Upper-body centre: where the arms/hand are when someone badges (the feet
            # are hidden behind the turnstile body in this camera view).
            cx, cy = (x1 + x2) / 2, y1 + 0.5 * (y2 - y1)
            best = None
            for rx1, ry1, rx2, ry2 in self.rois:
                near = x1 < rx2 + self.margin and x2 > rx1 - self.margin and y1 < ry2 + self.margin and y2 > ry1 - self.margin
                if not near:
                    continue
                dist = (((rx1 + rx2) / 2 - cx) ** 2 + ((ry1 + ry2) / 2 - cy) ** 2) ** 0.5
                best = dist if best is None else min(best, dist)
            if best is not None:
                self.samples.setdefault(int(track_id), []).append((time_seconds, best, (x1 + x2) / 2, y2))

    def window(self, start, end):
        """[{"track_id", "samples": [[t, distance, foot_x, foot_y], ...]}] for samples inside [start, end]."""
        out = []
        for track_id, rows in self.samples.items():
            inside = [[t, d, fx, fy] for t, d, fx, fy in rows if start <= t <= end]
            if inside:
                out.append({"track_id": track_id, "samples": inside, "last_seen": self.last_seen.get(track_id)})
        return out
