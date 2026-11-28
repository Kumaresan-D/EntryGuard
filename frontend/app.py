"""Streamlit frontend: upload turnstile CCTV footage, submit it to the FastAPI backend, show results.

This process runs no detection itself - it's a client of the backend
(POST /jobs, GET /jobs/{id}, GET /jobs/{id}/violations/{index}/screenshot),
the same one usable directly via curl/Swagger.
"""

import tempfile
import time
import uuid
from pathlib import Path

import cv2
import numpy as np
import requests
import streamlit as st
from streamlit_image_coordinates import streamlit_image_coordinates

from config import (
    API_BASE_URL,
    API_KEY,
    DEFAULT_CONFIDENCE_THRESHOLD,
    DEFAULT_EVENT_GAP_SECONDS,
    DEFAULT_ZONE,
    DEFAULT_ZONE_FRAME_SIZE,
    RESTRICTED_ZONE,
    ZONE_POINT_COUNT,
)

http = requests.Session()
if API_KEY:
    http.headers["X-API-Key"] = API_KEY

TEMP_DIR = Path(tempfile.gettempdir())
PREVIEW_MAX_WIDTH = 800
ZONE_PREVIEW_COLOR = (0, 165, 255)
POLL_INTERVAL_SECONDS = 1
ATTENDANCE_WAIT_SECONDS = 120  # how long to wait for the check-in/out matching before showing video-only results
UPLOAD_TIMEOUT_SECONDS = 600  # generous enough for uploads up to the 2 GB cap

if "session_id" not in st.session_state:
    st.session_state.session_id = uuid.uuid4().hex


def read_first_frame(video_path):
    cap = cv2.VideoCapture(str(video_path))
    ok, frame = cap.read()
    cap.release()
    return frame if ok else None


def run_job(uploaded_file, confidence_threshold, zone, event_gap_seconds):
    """Uploads to the backend, polls until done, and returns the final job dict."""
    params = {
        "confidence_threshold": confidence_threshold,
        "event_gap_seconds": event_gap_seconds,
        "zone": ",".join(f"{coord}" for point in zone for coord in point),
    }

    with st.spinner("Uploading to detection API..."):
        response = http.post(
            f"{API_BASE_URL}/jobs",
            params=params,
            files={"file": (uploaded_file.name, uploaded_file.getvalue(), "application/octet-stream")},
            timeout=UPLOAD_TIMEOUT_SECONDS,
        )
    response.raise_for_status()
    job_id = response.json()["job_id"]

    progress_bar = st.progress(0.0)
    live_view = st.empty()
    with st.spinner("Processing..."):
        while True:
            status_response = http.get(f"{API_BASE_URL}/jobs/{job_id}", timeout=10)
            status_response.raise_for_status()
            job = status_response.json()

            if job["status"] == "PROCESSING" and job.get("progress") is not None:
                progress_bar.progress(job["progress"])
                try:
                    preview = http.get(f"{API_BASE_URL}/jobs/{job_id}/preview", timeout=5)
                    if preview.status_code == 200:
                        live_view.image(preview.content, caption="Live detection", use_container_width=True)
                except requests.RequestException:
                    pass  # the live view is a nicety; never break polling over it
            elif job["status"] in ("SUCCESS", "FAILURE"):
                break

            time.sleep(POLL_INTERVAL_SECONDS)

    live_view.empty()
    progress_bar.progress(1.0)

    # The check-in/out matching runs as a second task after the video; wait for
    # it so the page shows the final result, not the video-only one.
    if job["status"] == "SUCCESS" and job.get("attendance") == "pending":
        deadline = time.time() + ATTENDANCE_WAIT_SECONDS
        with st.spinner("Matching check-in/out records..."):
            while job.get("attendance") == "pending" and time.time() < deadline:
                time.sleep(POLL_INTERVAL_SECONDS)
                status_response = http.get(f"{API_BASE_URL}/jobs/{job_id}", timeout=10)
                status_response.raise_for_status()
                job = status_response.json()
    return job


st.set_page_config(page_title="Turnstile Tailgate Detection POC", layout="centered")
st.title("Turnstile Tailgate Detection POC")
st.caption(
    "Upload CCTV footage of the turnstile. Mark the passage zone to detect when more than one "
    "person passes through in a single turnstile activation (CCTV-only for now, no eSSL access-log correlation yet)."
)

confidence_threshold = st.slider("Confidence threshold", 0.1, 0.9, DEFAULT_CONFIDENCE_THRESHOLD, 0.05)
uploaded_file = st.file_uploader("Upload video", type=["mp4", "avi", "mov", "mkv"])

if uploaded_file is not None:
    suffix = Path(uploaded_file.name).suffix or ".mp4"
    preview_input_path = TEMP_DIR / f"preview_{st.session_state.session_id}{suffix}"
    preview_input_path.write_bytes(uploaded_file.getbuffer())

    st.subheader("Original video")
    st.video(uploaded_file.getvalue())

    st.subheader("Turnstile passage zone")
    st.caption(f"Click {ZONE_POINT_COUNT} points on the frame to place the corners of the turnstile passage zone, in any order/orientation. The red area (glass door) is restricted: anyone entering it is a violation.")

    frame = read_first_frame(preview_input_path)
    if frame is not None and "zone_points" not in st.session_state and DEFAULT_ZONE:
        # Pre-fill the default zone, scaled to this video's resolution.
        sx, sy = frame.shape[1] / DEFAULT_ZONE_FRAME_SIZE[0], frame.shape[0] / DEFAULT_ZONE_FRAME_SIZE[1]
        st.session_state.zone_points = [(x * sx, y * sy) for x, y in DEFAULT_ZONE]
    zone_points = st.session_state.get("zone_points", [])
    if frame is None:
        st.warning("Could not read a preview frame from this video.")
    else:
        frame_h, frame_w = frame.shape[:2]
        scale = min(1.0, PREVIEW_MAX_WIDTH / frame_w)
        preview = cv2.resize(frame, (int(frame_w * scale), int(frame_h * scale))) if scale < 1.0 else frame.copy()

        if RESTRICTED_ZONE:
            # Restricted area (BGR red): anyone entering it is a violation.
            area = np.array([(int(x * (frame_w / DEFAULT_ZONE_FRAME_SIZE[0]) * scale), int(y * (frame_h / DEFAULT_ZONE_FRAME_SIZE[1]) * scale)) for x, y in RESTRICTED_ZONE], dtype=np.int32)
            shade = preview.copy()
            cv2.fillPoly(shade, [area], (0, 0, 255))
            cv2.addWeighted(shade, 0.3, preview, 0.7, 0, preview)
            cv2.polylines(preview, [area], isClosed=True, color=(0, 0, 255), thickness=2)
            cv2.putText(preview, "RESTRICTED", (int(area[:, 0].min()), max(int(area[:, 1].min()) - 6, 12)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 255), 1)

        scaled_points = [(int(x * scale), int(y * scale)) for x, y in zone_points]
        for point in scaled_points:
            cv2.circle(preview, point, 5, ZONE_PREVIEW_COLOR, -1)
        if len(scaled_points) >= 2:
            polygon = np.array(scaled_points, dtype=np.int32)
            cv2.polylines(preview, [polygon], isClosed=len(scaled_points) == ZONE_POINT_COUNT, color=ZONE_PREVIEW_COLOR, thickness=2)

        preview_rgb = cv2.cvtColor(preview, cv2.COLOR_BGR2RGB)
        coords = streamlit_image_coordinates(preview_rgb, key="zone_picker")

        if coords is not None and coords != st.session_state.get("_last_zone_click") and len(zone_points) < ZONE_POINT_COUNT:
            st.session_state._last_zone_click = coords
            zone_points = zone_points + [(coords["x"] / scale, coords["y"] / scale)]
            st.session_state.zone_points = zone_points
            st.rerun()

        if zone_points:
            st.caption("Zone points: " + ", ".join(f"({x:.0f}, {y:.0f})" for x, y in zone_points))
            if st.button("Clear zone"):
                st.session_state.zone_points = []
                st.session_state.pop("_last_zone_click", None)
                st.rerun()
        if DEFAULT_ZONE and st.button("Reset to default zone"):
            sx, sy = frame_w / DEFAULT_ZONE_FRAME_SIZE[0], frame_h / DEFAULT_ZONE_FRAME_SIZE[1]
            st.session_state.zone_points = [(x * sx, y * sy) for x, y in DEFAULT_ZONE]
            st.rerun()

    zone = tuple(zone_points) if len(zone_points) == ZONE_POINT_COUNT else None

    if zone is None:
        st.info(f"Place all {ZONE_POINT_COUNT} zone points above to enable detection.")
    else:
        event_gap_seconds = st.slider(
            "Passage event window (seconds)",
            0.5,
            8.0,
            DEFAULT_EVENT_GAP_SECONDS,
            0.5,
            help="People entering the zone within this many seconds of each other count as the same turnstile cycle.",
        )

        if st.button("Run detection"):
            try:
                job = run_job(uploaded_file, confidence_threshold, zone, event_gap_seconds)
            except requests.exceptions.ConnectionError:
                st.error(f"Could not reach the detection API at {API_BASE_URL} - is it running?")
                st.stop()
            except requests.exceptions.RequestException as exc:
                st.error(f"Detection API request failed: {exc}")
                st.stop()

            if job["status"] == "FAILURE":
                st.error(f"Detection failed: {job.get('error')}")
                st.stop()

            st.success("Done.")

            # Totals come from the API; sum the passages if a result predates those fields.
            def direction_total(direction):
                return sum((p.get("directions") or {}).get(direction, 0) for p in job.get("passages") or [])

            c1, c2, c3 = st.columns(3)
            c1.metric("Check-in", job["check_in_count"] if "check_in_count" in job else direction_total("in"))
            c2.metric("Check-out", job["check_out_count"] if "check_out_count" in job else direction_total("out"))
            restricted = job.get("restricted_entries") or []
            c3.metric("Violations", len(job["violations"]) + len(restricted))
            if job.get("direction_unknown_count"):
                st.caption(
                    f"{job['direction_unknown_count']} person(s) had no clear direction (barely moved before entering "
                    "the zone), so they are not counted as check-in or check-out."
                )

            if job.get("attendance") == "unavailable":
                st.caption("No attendance data was used (no video start time or database), so this is judged from the video alone.")
            elif job.get("attendance") == "pending":
                st.caption("Check-in/out matching is still running - these are video-only results. Reload in a moment for the final ones.")
            elif job.get("attendance") == "failed":
                st.caption("Check-in/out matching failed, so these are video-only results.")

            reconciliation = job.get("reconciliation")
            if reconciliation and reconciliation["in"]["swipes_total"] is not None:
                st.write("**Camera vs check-in/out records**")
                for label, key in (("Check-in", "in"), ("Check-out", "out")):
                    row = reconciliation[key]
                    same = row["people"] == row["swipes_total"]
                    st.write(
                        f"- {label}: {row['people']} people seen, {row['swipes_total']} swipes in the video's time "
                        f"({row['swipes_matched']} matched to a passage) - " + ("counts match" if same else "**counts differ**")
                    )

            if restricted:
                st.error(f"Restricted area (glass door) entered {len(restricted)} time(s):")
                for entry in restricted:
                    minutes, seconds = divmod(entry["time"], 60)
                    st.write(f"- {int(minutes):02d}:{seconds:05.2f} - person #{entry['track_id']} crossed the restricted area")
                    near = entry.get("nearby_swipes") or []
                    note = entry.get("attendance")
                    if near:
                        st.caption("Check-in/out nearby: " + ", ".join(f"{s.get('employee_name') or s.get('employee')} {s['log_type']} {s['time'][11:19]}" for s in near))
                    elif note == "no_swipe":
                        st.caption("No check-in/out recorded around this time")
                    elif note == "unavailable":
                        st.caption("Check-in/out data unavailable - not verified")
                    else:
                        st.caption("Check-in/out check pending...")
                    if entry.get("has_screenshot"):
                        shot = http.get(
                            f"{API_BASE_URL}/jobs/{job['job_id']}/restricted/{entry['screenshot_index']}/screenshot", timeout=10
                        )
                        if shot.ok:
                            st.image(shot.content)

            if job["violations"]:
                st.warning("Passages flagged from the video:")
                for index, violation in enumerate(job["violations"]):
                    minutes, seconds = divmod(violation["start_time"], 60)
                    status = violation.get("status", "").replace("_", " ")
                    directions = violation.get("directions") or {}
                    direction_text = ", ".join(f"{n} {d}" for d, n in directions.items() if n)
                    st.write(
                        f"- {int(minutes):02d}:{seconds:05.2f} - {violation['person_count']} people in one passage"
                        + (f" ({direction_text})" if direction_text else "")
                        + (f" - **{status}**: {violation['reason']}" if status else "")
                    )
                    for ev in violation.get("evidence") or []:
                        who = ev.get("employee") or "?"
                        text = (
                            f"{ev['log_type'].upper()} swipe ({who}) at {ev['swipe_time']}s: "
                            f"nearest the scanner = #{ev['puncher']}" if ev.get("puncher") is not None
                            else f"{ev['log_type'].upper()} swipe ({who}) at {ev['swipe_time']}s: nobody identified at the scanner"
                        )
                        if ev.get("puncher") is not None:
                            text += f" ({ev['distance_to_scanner']} px away"
                            text += ")"
                            text += f"; crossed: {', '.join('#' + str(c) for c in ev['crossers']) or 'nobody'}"
                        st.caption(text)
                    screenshot_index = violation.get("screenshot_index", index)
                    if screenshot_index is not None:
                        shot_url = f"{API_BASE_URL}/jobs/{job['job_id']}/violations/{screenshot_index}/screenshot"
                    elif violation.get("passage_index") is not None:
                        # Not flagged by the camera alone (e.g. judged from the swipes): the picture
                        # taken when the passage began.
                        shot_url = f"{API_BASE_URL}/jobs/{job['job_id']}/passages/{violation['passage_index']}/screenshot"
                    else:
                        shot_url = None
                    if shot_url:
                        screenshot_response = http.get(shot_url, timeout=10)
                        if screenshot_response.ok:
                            st.image(screenshot_response.content)
