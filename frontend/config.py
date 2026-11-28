"""Frontend-only configuration - deliberately independent of backend/config.py
so the Streamlit app stays a pure HTTP client with no import-level coupling
to backend internals (model paths, Celery, NVR credentials, etc.).
"""

import os

# The FastAPI backend's base URL - override if it's running elsewhere.
API_BASE_URL = os.environ.get("ENTRYGUARD_API_URL", "http://127.0.0.1:8000")
# Sent as X-API-Key on every call when the backend has API_KEY set.
API_KEY = os.environ.get("ENTRYGUARD_API_KEY", "")

DEFAULT_CONFIDENCE_THRESHOLD = 0.4
DEFAULT_EVENT_GAP_SECONDS = 1.0

# Must match backend.config.ZONE_POINT_COUNT - the number of points the zone
# picker below collects before a job can be submitted.
ZONE_POINT_COUNT = 4

# Pre-filled zone for the North West turnstile camera, as x,y pairs in pixels of
# a DEFAULT_ZONE_FRAME_SIZE frame (scaled to the actual video's size). Override
# with ENTRYGUARD_DEFAULT_ZONE="x1,y1,x2,y2,x3,y3,x4,y4"; set it to "" for no default.
# Previous defaults: 668,565,805,562,830,700,705,715 (28-10), 625,540,720,535,745,715,630,725 (too narrow). 628,539,... covers where feet land on the 24-11 footage.
DEFAULT_ZONE_FRAME_SIZE = (1920, 1080)
_zone_text = os.environ.get("ENTRYGUARD_DEFAULT_ZONE", "628,539,817,556,833,706,633,728")
_zone_numbers = [float(v) for v in _zone_text.split(",") if v.strip()]
# The restricted area (glass door) shown on the picker, same pixels/format as the
# backend's RESTRICTED_ZONE (the backend does the actual detecting). "" = not drawn.
_restricted_text = os.environ.get("RESTRICTED_ZONE", "992,410,1085,398,1232,548,1212,578,1000,615")
_restricted_numbers = [float(v) for v in _restricted_text.split(",") if v.strip()]
RESTRICTED_ZONE = (
    [(_restricted_numbers[i], _restricted_numbers[i + 1]) for i in range(0, len(_restricted_numbers) - 1, 2)]
    if len(_restricted_numbers) >= 6 and len(_restricted_numbers) % 2 == 0
    else []
)

DEFAULT_ZONE = (
    [(_zone_numbers[i], _zone_numbers[i + 1]) for i in range(0, len(_zone_numbers), 2)]
    if len(_zone_numbers) == ZONE_POINT_COUNT * 2
    else []
)
