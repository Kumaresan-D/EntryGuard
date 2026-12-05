"""Central configuration for the detection POC."""

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()  # loads .env if present - see .env.example; never hardcode secrets here

_REPO_ROOT = Path(__file__).resolve().parent.parent

BASE_MODEL_PATH = "yolov8s.pt"
_OPENVINO_MODEL_DIR = _REPO_ROOT / f"{Path(BASE_MODEL_PATH).stem}_openvino_model"

# OpenVINO (Intel's inference runtime) runs YOLO ~3x faster than plain
# PyTorch on CPU-only machines like this one - run scripts/export_model.py
# once to generate it. Falls back to the plain .pt model if that hasn't
# been done.
MODEL_PATH = str(_OPENVINO_MODEL_DIR) if _OPENVINO_MODEL_DIR.is_dir() else BASE_MODEL_PATH

# Streamlit talks to the FastAPI service over HTTP as a plain client -
# override for a backend running elsewhere.
API_BASE_URL = os.environ.get("ENTRYGUARD_API_URL", "http://127.0.0.1:8000")
NGROK_DOMAIN = os.environ.get("NGROK_DOMAIN", "")

# COCO class id for "person"
PERSON_CLASS_ID = 0

DEFAULT_CONFIDENCE_THRESHOLD = 0.4

# Distinct people entering the turnstile zone within this many seconds of
# each other are treated as the same passage event. Tune to roughly how
# long one turnstile activation/rotation takes.
DEFAULT_EVENT_GAP_SECONDS = 1.0

# Number of points the zone picker (frontend/app.py) and NVR_ZONE (below) use
# to mark the turnstile passage - an arbitrary polygon of this many vertices,
# in any order/orientation. TailgateDetector._is_inside does a real
# point-in-polygon test, so any count >= 3 works without other code changes.
ZONE_POINT_COUNT = 4

# Which way a person moves across the frame when checking IN, as "dx,dy" in
# image coordinates (x grows right, y grows down): "0,1" = walking down the
# frame is check-in, "-1,0" = walking left. Unset = direction unknown, and
# detection behaves exactly as before (any 2+ people in one event is a violation).
_ENTRY_DIRECTION_RAW = os.environ.get("ENTRY_DIRECTION", "0,1").strip()
ENTRY_DIRECTION = None
if _ENTRY_DIRECTION_RAW:
    _dx, _dy = (float(v) for v in _ENTRY_DIRECTION_RAW.split(","))
    _norm = (_dx**2 + _dy**2) ** 0.5
    if _norm:
        ENTRY_DIRECTION = (_dx / _norm, _dy / _norm)

# "Who badged?" check: the person standing at the scanner when a swipe happened
# should be the person who crosses. People within PUNCHER_MARGIN_PIXELS of
# SCANNER_ROI are tracked; a swipe is tied to whoever was nearest the scanner
# within +-PUNCHER_WINDOW_SECONDS of it. Needs SCANNER_ROI; PUNCHER_CHECK=false turns it off.
PUNCHER_CHECK = os.environ.get("PUNCHER_CHECK", "true").strip().lower() not in ("0", "false", "no")
PUNCHER_MARGIN_PIXELS = int(os.environ.get("PUNCHER_MARGIN_PIXELS", "120"))
PUNCHER_WINDOW_SECONDS = float(os.environ.get("PUNCHER_WINDOW_SECONDS", "2.0"))

# Restricted area: nobody may walk here (the glass door beside the turnstile).
# Anyone entering it is a violation. "x1,y1,x2,y2,..." in 1920x1080 frame pixels
# (any vertex count >= 3); RESTRICTED_ZONE="" turns the check off.
_RESTRICTED_ZONE_RAW = os.environ.get("RESTRICTED_ZONE", "992,410,1085,398,1232,548,1212,578,1000,615").strip()
RESTRICTED_ZONE = None
if _RESTRICTED_ZONE_RAW:
    _rz = [float(v) for v in _RESTRICTED_ZONE_RAW.split(",")]
    if len(_rz) >= 6 and len(_rz) % 2 == 0:
        RESTRICTED_ZONE = tuple(zip(_rz[0::2], _rz[1::2]))
# A person only counts as crossing the restricted area once they have moved this
# many pixels inside it from where they stepped in (touching its edge is not enough).
RESTRICTED_MIN_CROSSING_PIXELS = float(os.environ.get("RESTRICTED_MIN_CROSSING_PIXELS", "60"))
# ...and must do so within this many seconds (a walking pace); standing/lingering never counts.
# A crossing must happen within this long of stepping into the zone; staying longer = loitering.
# A crossing must cover this fraction of the area's longest span, in a line at least this straight
# (net distance / distance actually walked). Standing in the area never does.
RESTRICTED_TRAVERSE_FRACTION = float(os.environ.get("RESTRICTED_TRAVERSE_FRACTION", "0.25"))
RESTRICTED_MIN_STRAIGHTNESS = float(os.environ.get("RESTRICTED_MIN_STRAIGHTNESS", "0.45"))
RESTRICTED_MAX_DWELL_SECONDS = float(os.environ.get("RESTRICTED_MAX_DWELL_SECONDS", "5.0"))
RESTRICTED_CROSSING_WINDOW_SECONDS = float(os.environ.get("RESTRICTED_CROSSING_WINDOW_SECONDS", "2.0"))
# Optional "dx,dy" = the way people go through the glass door in the image (e.g. "0,1" =
# toward the camera/down). Set, only movement along it counts. Empty = any direction.
_rcd = [float(v) for v in os.environ.get("RESTRICTED_CROSS_DIRECTION", "").split(",") if v.strip()]
RESTRICTED_CROSS_DIRECTION = None
if len(_rcd) == 2 and (_rcd[0] or _rcd[1]):
    _n = (_rcd[0] ** 2 + _rcd[1] ** 2) ** 0.5
    RESTRICTED_CROSS_DIRECTION = (_rcd[0] / _n, _rcd[1] / _n)

# A person's direction is the way they moved over the last DIRECTION_LOOKBACK_SECONDS
# before entering the zone; moving less than MIN_DIRECTION_DISTANCE_PIXELS
# in that time counts as "unknown" rather than guessing.
DIRECTION_LOOKBACK_SECONDS = 1.0
MIN_DIRECTION_DISTANCE_PIXELS = 15

BOX_COLOR = (0, 200, 0)
TEXT_COLOR = (255, 255, 255)

# Run YOLO detection/tracking on only 1 out of every FRAME_SKIP frames; the
# skipped frames' overlay reuses the last detected/tracked boxes so it
# doesn't flicker. Cuts inference cost roughly proportionally, at the cost
# of coarser per-frame timing precision (still fine for turnstile-speed
# passages relative to DEFAULT_EVENT_GAP_SECONDS).
FRAME_SKIP = 2

# People walking shoulder to shoulder overlap, and YOLO's non-max suppression drops
# the weaker of two overlapping boxes (default IoU 0.7), so one of them vanishes.
# A higher value keeps both. Raise toward 0.9 if people are still merged, lower it
# if one person starts getting two boxes.
# A weak box (confidence below the max) overlapping a stronger one by at least this IoU is a duplicate
# of the same person and is dropped.
DUPLICATE_BOX_IOU = float(os.environ.get("DUPLICATE_BOX_IOU", "0.6"))
DUPLICATE_BOX_MAX_CONFIDENCE = float(os.environ.get("DUPLICATE_BOX_MAX_CONFIDENCE", "0.6"))
TRACK_NMS_IOU = float(os.environ.get("TRACK_NMS_IOU", "0.85"))
# A person's box is about 0.35-0.55 wide per unit of height. A box wider than this
# (width/height) in the zone is two people YOLO could not separate, and counts as two.
# 0 turns the check off.
# Head zone: a second way to register a person. When someone's lower body is hidden
# (behind another person or the turnstile), the foot point never reaches the zone, so
# they would never count. A person also counts when the top-centre of their box (the
# head) is inside this polygon. "x1,y1,x2,y2,..." in 1920x1080 pixels; "" turns it off.
_HEAD_ZONE_RAW = os.environ.get("HEAD_ZONE", "560,90,830,90,830,200,560,200").strip()
HEAD_ZONE = None
if _HEAD_ZONE_RAW:
    _hz = [float(v) for v in _HEAD_ZONE_RAW.split(",")]
    if len(_hz) >= 6 and len(_hz) % 2 == 0:
        HEAD_ZONE = tuple(zip(_hz[0::2], _hz[1::2]))
# Head-only registrations are noisier (partly hidden people, fragmented track IDs):
# ignore weak ones, and treat a new track whose head is within HEAD_MERGE_PIXELS of
# someone registered in the last HEAD_MERGE_SECONDS as that same person.
HEAD_MIN_CONFIDENCE = float(os.environ.get("HEAD_MIN_CONFIDENCE", "0.5"))
HEAD_MERGE_PIXELS = float(os.environ.get("HEAD_MERGE_PIXELS", "120"))
HEAD_MERGE_SECONDS = float(os.environ.get("HEAD_MERGE_SECONDS", "1.5"))
# A real person is tracked for seconds; flickers and fragments of a partly hidden person
# last a few frames (0.2-0.4 s in the 24-11 footage) and were counted as extra people.
# A track only counts as a person once it has existed this long.
MIN_TRACK_SECONDS = float(os.environ.get("MIN_TRACK_SECONDS", "0.6"))
# Turned back: someone steps into the turnstile zone and walks back out the way they came
# instead of crossing. Needs ENTRY_DIRECTION (the lane's axis). The person has to travel
# at least RETURN_MIN_EXCURSION_PIXELS along the lane and then come back by at least
# (1 - RETURN_BACK_FRACTION) of that; they count as gone once unseen in the zone for
# RETURN_LEAVE_SECONDS. The passage becomes "review required". RETURN_CHECK=false turns it off.
RETURN_CHECK = os.environ.get("RETURN_CHECK", "true").strip().lower() not in ("0", "false", "no")
RETURN_MIN_EXCURSION_PIXELS = float(os.environ.get("RETURN_MIN_EXCURSION_PIXELS", "50"))
RETURN_BACK_FRACTION = float(os.environ.get("RETURN_BACK_FRACTION", "0.4"))
RETURN_LEAVE_SECONDS = float(os.environ.get("RETURN_LEAVE_SECONDS", "1.5"))
# A person registers at their first zone entry. If they leave the zone (queueing, stepping
# aside) and come back at least this many seconds later, that is a new passage attempt -
# otherwise their real crossing would never be compared with a swipe. 0 = first entry only.
REENTRY_SECONDS = float(os.environ.get("REENTRY_SECONDS", "5.0"))
MERGED_BOX_ASPECT_RATIO = float(os.environ.get("MERGED_BOX_ASPECT_RATIO", "0.8"))

# Size of each chunk read/written while saving an upload, so
# services/job_service.py never holds a whole (possibly multi-GB) upload in
# memory at once.
UPLOAD_CHUNK_SIZE_BYTES = 1024 * 1024

STORAGE_DIR = _REPO_ROOT / "storage"
LOG_DIR = _REPO_ROOT / "logs"
UPLOAD_DIR = STORAGE_DIR / "uploads"
VIOLATIONS_DIR = STORAGE_DIR / "violations"

# Live preview: while a job runs, the worker overwrites one annotated JPEG per
# job (boxes + track IDs + zone) every PREVIEW_EVERY_N_ANALYSED_FRAMES analysed
# frames; GET /jobs/{id}/preview serves the latest. 0 disables it.
PREVIEW_DIR = STORAGE_DIR / "previews"
PREVIEW_EVERY_N_ANALYSED_FRAMES = int(os.environ.get("PREVIEW_EVERY_N_ANALYSED_FRAMES", "3"))
PREVIEW_MAX_WIDTH = int(os.environ.get("PREVIEW_MAX_WIDTH", "960"))

# Celery runs on the local filesystem for this POC: no broker/result-store
# service to install or keep running. Swap these for a real broker
# (e.g. redis://...) later without touching routes/services/worker.
CELERY_BROKER_DIR = STORAGE_DIR / "broker"
CELERY_RESULTS_DIR = STORAGE_DIR / "results"

# Production: set CELERY_BROKER_URL / CELERY_RESULT_BACKEND (e.g. redis://redis:6379/0) -
# a real broker is what allows several workers to run safely. Unset = filesystem (POC).
CELERY_BROKER_URL = os.environ.get("CELERY_BROKER_URL", "").strip() or "filesystem://"
CELERY_RESULT_BACKEND = os.environ.get("CELERY_RESULT_BACKEND", "").strip() or f"file:///{CELERY_RESULTS_DIR.resolve().as_posix()}"
CELERY_USES_FILESYSTEM = CELERY_BROKER_URL.startswith("filesystem")

# Optional shared secret. Set API_KEY and every route except /health, /docs and
# /openapi.json requires an "X-API-Key" header with that value. Unset = open (POC).
API_KEY = os.environ.get("API_KEY", "").strip()

# --- NVR download automation (scripts/nvr_download.py / scripts/upload_downloaded_videos.py) ---
# Credentials and the NVR's address come from environment variables / .env
# (see .env.example) - never hardcode them here or anywhere committed.
NVR_URL = os.environ.get("NVR_URL")
NVR_USERNAME = os.environ.get("NVR_USERNAME")
NVR_PASSWORD = os.environ.get("NVR_PASSWORD")
NVR_CHANNEL_LABEL = os.environ.get("NVR_CHANNEL_LABEL", "North West")
NVR_ROWS_TO_DOWNLOAD = int(os.environ.get("NVR_ROWS_TO_DOWNLOAD", "3"))
# Download EVERY recording that overlaps the target day (a whole 24 h: ~16 segments of ~1 GB). Turn off
# (NVR_DOWNLOAD_FULL_DAY=false) to download only the first NVR_ROWS_TO_DOWNLOAD segments instead.
NVR_DOWNLOAD_FULL_DAY = os.environ.get("NVR_DOWNLOAD_FULL_DAY", "true").strip().lower() != "false"

# Headless by default (needed for an unattended Task Scheduler run - see
# scripts/setup_scheduled_tasks.ps1); set NVR_HEADLESS=false in .env to watch
# the browser while debugging selectors against the real NVR page.
NVR_HEADLESS = os.environ.get("NVR_HEADLESS", "true").strip().lower() != "false"

# Optional fixed turnstile zone polygon for this camera, as
# "x1,y1,x2,y2,...,xN,yN" - pick these once via the Streamlit app's zone
# picker against a frame from this camera. If unset,
# scripts/upload_downloaded_videos.py refuses to run (a zone is required).
# Falls back to ENTRYGUARD_DEFAULT_ZONE, then to this camera's turnstile zone, so scheduled
# NVR runs never stop for a missing zone. Set NVR_ZONE to override.
_NVR_ZONE_RAW = (
    os.environ.get("NVR_ZONE")
    or os.environ.get("ENTRYGUARD_DEFAULT_ZONE")
    or "628,539,817,556,833,706,633,728"
)
NVR_ZONE = None
if _NVR_ZONE_RAW:
    _zone_coords = [float(v) for v in _NVR_ZONE_RAW.split(",")]
    NVR_ZONE = tuple(zip(_zone_coords[0::2], _zone_coords[1::2]))

# The NVR saves "Download to PC" files through its browser plugin, which only keeps going while the
# page stays open, so nvr_download.py keeps the browser open until the files stop growing (or this
# many minutes pass). The worker is busy for that long, so keep it as short as a day's download needs.
NVR_DOWNLOAD_MAX_WAIT_MINUTES = int(os.environ.get("NVR_DOWNLOAD_MAX_WAIT_MINUTES", "480"))
# A finished download = no .part file and no size change for this many seconds.
NVR_DOWNLOAD_IDLE_SECONDS = int(os.environ.get("NVR_DOWNLOAD_IDLE_SECONDS", "180"))
# After a completed download, collect and process the videos this soon (seconds).
NVR_COLLECT_AFTER_DOWNLOAD_SECONDS = int(os.environ.get("NVR_COLLECT_AFTER_DOWNLOAD_SECONDS", "60"))
# While the NVR is still saving, look for newly finished videos this often and process each one.
NVR_WATCH_INTERVAL_SECONDS = int(os.environ.get("NVR_WATCH_INTERVAL_SECONDS", "60"))

# How long after POST /nvr/download triggers the download to wait before
# automatically collecting and uploading whatever the NVR saved locally (see
# backend/worker/nvr_tasks.py). A fixed guess, not an actual "download
# finished" check - if the NVR sometimes takes longer, raise this.
NVR_UPLOAD_DELAY_SECONDS = int(os.environ.get("NVR_UPLOAD_DELAY_SECONDS", str(2 * 60 * 60)))

# Local time the API's APScheduler (backend/scheduler.py) triggers the NVR
# download each day; default 00:00 (downloads the day that just ended).
# NVR_SCHEDULER_ENABLED=false turns the scheduler off.
NVR_SCHEDULER_ENABLED = os.environ.get("NVR_SCHEDULER_ENABLED", "true").strip().lower() != "false"
NVR_SCHEDULE_HOUR = int(os.environ.get("NVR_SCHEDULE_HOUR", "0"))
NVR_SCHEDULE_MINUTE = int(os.environ.get("NVR_SCHEDULE_MINUTE", "0"))

# Where the NVR's own "Download to PC" drops files (<source>/<date>/...); not
# controllable from here, default is the user profile. Once a date's download
# is collected, its videos are moved into NVR_VIDEOS_DIR/<date>/ - a dedicated
# folder that the pipeline then processes from and keeps its upload_log.json in.
NVR_DOWNLOAD_SOURCE_DIR = Path(os.environ.get("NVR_DOWNLOAD_SOURCE_DIR") or Path.home())
NVR_VIDEOS_DIR = Path(os.environ.get("NVR_VIDEOS_DIR") or STORAGE_DIR / "nvr_videos")

# Videos in NVR_VIDEOS_DIR/<date> are deleted once <date> is more than this many
# days old (see backend/scheduler.py). Only the video files go - upload_log.json
# stays so GET /nvr/images/{date} keeps working. 0 or less disables cleanup.
NVR_VIDEO_RETENTION_DAYS = int(os.environ.get("NVR_VIDEO_RETENTION_DAYS", "15"))

# --- Attendance (check-in / check-out) data in MongoDB ---
# The external attendance API is synced into this collection (see
# services/attendance_service.py); each document has: employee, time
# ("DD-MM-YYYY HH:MM:SS" string or a real datetime), employee_name,
# device_id, log_type ("in" / "out"). Unset MONGO_URI = attendance matching is
# off and every passage is judged from the video alone.
MONGO_URI = os.environ.get("MONGO_URI", "").strip()
MONGO_DB = os.environ.get("MONGO_DB", "entryguard").strip()
MONGO_ATTENDANCE_COLLECTION = os.environ.get("MONGO_ATTENDANCE_COLLECTION", "attendance_logs").strip()
MONGO_TIMEOUT_MS = int(os.environ.get("MONGO_TIMEOUT_MS", "3000"))
# Static fallback: a tab-separated file (Employee, Time, Log Type, Employee Name)
# used when MONGO_URI is unset. Set ATTENDANCE_STATIC_FILE="" to disable it.
ATTENDANCE_STATIC_FILE = os.environ.get(
    "ATTENDANCE_STATIC_FILE", str(_REPO_ROOT / "backend" / "data" / "static_attendance.tsv")
).strip()
ATTENDANCE_USE_STATIC = not MONGO_URI and bool(ATTENDANCE_STATIC_FILE) and Path(ATTENDANCE_STATIC_FILE).is_file()
ATTENDANCE_ENABLED = bool(MONGO_URI) or ATTENDANCE_USE_STATIC
ATTENDANCE_TIME_FORMAT = "%d-%m-%Y %H:%M:%S"

# Only swipes from these device_ids count for this camera's turnstile (comma
# separated). Empty = every device in the collection.
ATTENDANCE_DEVICE_IDS = tuple(v.strip() for v in os.environ.get("ATTENDANCE_DEVICE_IDS", "10,11").split(",") if v.strip())

# Optional: pull from the external attendance API into MongoDB on a schedule
# (backend/scheduler.py). Needs MONGO_URI too; both unset = no sync job.
ATTENDANCE_API_URL = os.environ.get("ATTENDANCE_API_URL", "").strip()
ATTENDANCE_API_TOKEN = os.environ.get("ATTENDANCE_API_TOKEN", "").strip()
# ERP check-in/out API: POST with secret_key + from_date/to_date (YYYY-MM-DD), answers {"message": [records]}.
# The key is a secret: keep it in .env only. Used by services.attendance_service.sync_checkins_for_date,
# which the NVR download task calls for the day it is about to download.
CHECKIN_API_URL = os.environ.get("CHECKIN_API_URL", "").strip()
CHECKIN_API_KEY = os.environ.get("CHECKIN_API_KEY", "").strip()
ATTENDANCE_SYNC_MINUTES = int(os.environ.get("ATTENDANCE_SYNC_MINUTES", "15"))

# A swipe belongs to a passage if it happened within this long before the
# first person entered the zone (people swipe, then walk through) or after the
# last one.
SWIPE_WINDOW_BEFORE_SECONDS = float(os.environ.get("SWIPE_WINDOW_BEFORE_SECONDS", "10"))
SWIPE_WINDOW_AFTER_SECONDS = float(os.environ.get("SWIPE_WINDOW_AFTER_SECONDS", "10"))

# Added to video time to get the attendance device's clock: NVR clock and the
# eSSL device clock are rarely identical (seconds, sometimes minutes, apart).
VIDEO_TIME_OFFSET_SECONDS = float(os.environ.get("VIDEO_TIME_OFFSET_SECONDS", "0"))

# A possible-tailgating call is downgraded to "review required" when any
# person's detection confidence at entry was below this.
LOW_CONFIDENCE_THRESHOLD = float(os.environ.get("LOW_CONFIDENCE_THRESHOLD", "0.5"))

# Finds the recording's start time in an NVR file name: six number groups
# (year, month, day, hour, minute, second) with optional single separators.
VIDEO_START_FILENAME_REGEX = os.environ.get(
    "VIDEO_START_FILENAME_REGEX", r"(\d{4})\D?(\d{2})\D?(\d{2})\D?(\d{2})\D?(\d{2})\D?(\d{2})"
)

# Fallback for files whose names carry no start time: read the clock the camera
# draws on the picture (core/video_clock.py, needs `easyocr`). VIDEO_CLOCK_ROI is
# "x1,y1,x2,y2" in video pixels around that text (unset = top-left of the frame);
# The text is expected as DD-MM-YYYY ... HH:MM:SS ("28-10-2026 Wed 13:30:13").
VIDEO_CLOCK_OCR_ENABLED = os.environ.get("VIDEO_CLOCK_OCR_ENABLED", "true").strip().lower() == "true"
_VIDEO_CLOCK_ROI_RAW = os.environ.get("VIDEO_CLOCK_ROI", "").strip()
VIDEO_CLOCK_ROI = tuple(int(float(v)) for v in _VIDEO_CLOCK_ROI_RAW.split(",")) if _VIDEO_CLOCK_ROI_RAW else None
VIDEO_CLOCK_SAMPLE_SECONDS = (0.0, 2.0, 4.0, 6.0, 8.0)  # where in the video the clock is read

# --- Hand branch: is a hand touching the scanner? ---
# SCANNER_ROI is "x1,y1,x2,y2" in video pixels; HAND_MODEL_PATH is a trained
# Ultralytics classification model (scripts/train_hand_classifier.py) whose
# classes include HAND_TOUCH_CLASS. Either unset = hand branch off.
_SCANNER_ROI_RAW = os.environ.get("SCANNER_ROI", "815,325,890,445").strip()
# One reader per entry/exit side: separate several areas with ";" ("x1,y1,x2,y2;x1,y1,x2,y2").
SCANNER_ROIS = tuple(
    tuple(int(float(v)) for v in part.split(",")) for part in _SCANNER_ROI_RAW.split(";") if part.strip()
)
SCANNER_ROI = SCANNER_ROIS[0] if SCANNER_ROIS else None  # first area (used by the training-data scripts)
HAND_MODEL_PATH = os.environ.get("HAND_MODEL_PATH", "models/hand_classifier.pt").strip()
# The classifier looks at this fixed area (video pixels), the same one it was
# trained on - the reader plus the red card pad and a margin - not at SCANNER_ROI.
# Empty = use SCANNER_ROI itself.
_HAND_CLASSIFIER_CROP_RAW = os.environ.get("HAND_CLASSIFIER_CROP", "775,285,920,445").strip()
HAND_CLASSIFIER_CROP = (
    tuple(int(float(v)) for v in _HAND_CLASSIFIER_CROP_RAW.split(",")) if _HAND_CLASSIFIER_CROP_RAW else None
)
HAND_TOUCH_CLASS = os.environ.get("HAND_TOUCH_CLASS", "touching").strip()
HAND_MIN_CONFIDENCE = float(os.environ.get("HAND_MIN_CONFIDENCE", "0.6"))
HAND_MIN_FRAMES = int(os.environ.get("HAND_MIN_FRAMES", "3"))

# Which detector feeds the hand branch: "mediapipe" (21 hand landmarks, no
# training needed - the default) or "classifier" (the trained touching /
# not-touching model at HAND_MODEL_PATH). Setting SCANNER_ROI is what turns the
# branch on; "classifier" additionally needs HAND_MODEL_PATH.
HAND_BACKEND = os.environ.get("HAND_BACKEND", "classifier").strip().lower()
# "yolo": a YOLO26 hand detector (HAND_MODEL_PATH, trained with
# scripts/train_hand_detector.py); a hand counts as at the scanner when its box
# overlaps SCANNER_ROI. HAND_YOLO_CLASS is the class name (empty = any class).
HAND_YOLO_CLASS = os.environ.get("HAND_YOLO_CLASS", "hand").strip()
HAND_LANDMARKER_PATH = Path(os.environ.get("HAND_LANDMARKER_PATH") or STORAGE_DIR / "models" / "hand_landmarker.task")
HAND_LANDMARKER_URL = os.environ.get(
    "HAND_LANDMARKER_URL",
    "https://storage.googleapis.com/mediapipe-models/hand_landmarker/hand_landmarker/float16/latest/hand_landmarker.task",
)
HAND_DETECTION_CONFIDENCE = float(os.environ.get("HAND_DETECTION_CONFIDENCE", "0.5"))
# MediaPipe looks for hands in the scanner area grown by this many pixels, so
# a hand is seen approaching before it reaches the scanner itself.
HAND_SEARCH_MARGIN_PIXELS = int(os.environ.get("HAND_SEARCH_MARGIN_PIXELS", "80"))
HAND_ENABLED = bool(SCANNER_ROI) and (HAND_BACKEND == "mediapipe" or bool(HAND_MODEL_PATH))
# "yolo" and "classifier" both need HAND_MODEL_PATH; only "mediapipe" runs without it.

# Manifest filename (filename -> job_id) written into each NVR download date
# folder (Path.home() / "<date>") by both scripts/upload_downloaded_videos.py
# and backend/worker/nvr_tasks.py's collect_and_upload_task - GET
# /nvr/images/{date} reads this to know which jobs came from which date.
NVR_UPLOAD_LOG_FILENAME = "upload_log.json"

# --- MinIO object storage for violation screenshots ---
# Screenshots are written to VIOLATIONS_DIR first (that stays the pipeline's
# own source of truth), then mirrored into MinIO so GET /nvr/images/{date}
# can hand back a directly-fetchable image URL instead of only an index.
# Every MinIO setting comes from .env - never hardcode keys here.
# Unset MINIO_ENDPOINT/keys simply disables the whole integration and the
# API falls back to serving screenshots off local disk, so the POC still
# runs with no object store at all.
MINIO_ENDPOINT = os.environ.get("MINIO_ENDPOINT", "").strip()  # "host:port", no scheme
MINIO_ACCESS_KEY = os.environ.get("MINIO_ACCESS_KEY", "").strip()
MINIO_SECRET_KEY = os.environ.get("MINIO_SECRET_KEY", "").strip()
MINIO_BUCKET = os.environ.get("MINIO_BUCKET", "entryguard-violations").strip()

# true when MinIO is behind HTTPS; a plain local `minio server` is http.
MINIO_SECURE = os.environ.get("MINIO_SECURE", "false").strip().lower() == "true"

# How long a presigned screenshot URL stays valid. AWS SigV4 (which MinIO
# implements) caps this at 7 days, so anything larger is clamped below.
MINIO_URL_EXPIRY_SECONDS = min(int(os.environ.get("MINIO_URL_EXPIRY_SECONDS", str(24 * 60 * 60))), 7 * 24 * 60 * 60)

MINIO_ENABLED = bool(MINIO_ENDPOINT and MINIO_ACCESS_KEY and MINIO_SECRET_KEY)

# Optional: what the outside world should call MinIO, when that differs from
# MINIO_ENDPOINT (e.g. the API reaches it at 127.0.0.1:9000, but a caller
# coming in over ngrok cannot). Presigned URLs are generated against
# MINIO_ENDPOINT and then have their scheme+host swapped for this, which is
# signature-safe: SigV4 signs the path and query, not the host.
MINIO_PUBLIC_URL_BASE = os.environ.get("MINIO_PUBLIC_URL_BASE", "").strip().rstrip("/")

# Per-request connect/read timeout for MinIO calls. The SDK's stock client
# retries a dead endpoint with backoff, which turns "MinIO is down" into a
# multi-minute hang on GET /nvr/images/{date} instead of a quick fall back to
# local disk - so the client is built with this timeout and a single retry.
MINIO_TIMEOUT_SECONDS = float(os.environ.get("MINIO_TIMEOUT_SECONDS", "3"))

# After a failed reachability check, skip MinIO entirely for this long rather
# than paying the timeout again on every job in the same request.
MINIO_UNREACHABLE_COOLDOWN_SECONDS = float(os.environ.get("MINIO_UNREACHABLE_COOLDOWN_SECONDS", "60"))

# --- AI review of flagged passages (optional) ---
# With ANTHROPIC_API_KEY set and AI_REVIEW=true, every passage the rules flag gets a second opinion from a
# Claude vision model: ONE contact-sheet image (a few small frames from just before the crossing) plus the
# facts (swipe, who crossed). Only flagged passages are sent - never the whole video. The model can clear
# a false alarm or confirm it; any failure leaves the rule verdict as it was.
ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "").strip()
AI_REVIEW = os.environ.get("AI_REVIEW", "false").strip().lower() in ("1", "true", "yes") and bool(ANTHROPIC_API_KEY)
AI_REVIEW_MODEL = os.environ.get("AI_REVIEW_MODEL", "claude-sonnet-5-5")
AI_REVIEW_SECONDS_BEFORE = float(os.environ.get("AI_REVIEW_SECONDS_BEFORE", "6"))  # footage kept before each passage
AI_REVIEW_FRAMES = int(os.environ.get("AI_REVIEW_FRAMES", "6"))  # frames on the contact sheet
AI_REVIEW_FRAME_WIDTH = int(os.environ.get("AI_REVIEW_FRAME_WIDTH", "520"))
