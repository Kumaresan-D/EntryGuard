"""Attendance (check-in / check-out) records in MongoDB: reading them for
matching, and syncing them in from the external attendance API.

Degrades to "no data" rather than raising: when MONGO_URI is unset or MongoDB
is unreachable, fetch_swipes returns None and the rule engine falls back to
judging the passage from the video alone - so a database outage can never
fail a detection job.

pymongo is imported lazily so the API and worker still start without it.
"""

import csv
import logging
import re
from datetime import datetime, timedelta
from pathlib import Path

import requests

from backend.config import (
    ATTENDANCE_API_TOKEN,
    ATTENDANCE_API_URL,
    ATTENDANCE_DEVICE_IDS,
    ATTENDANCE_ENABLED,
    ATTENDANCE_STATIC_FILE,
    ATTENDANCE_TIME_FORMAT,
    CHECKIN_API_KEY,
    CHECKIN_API_URL,
    ATTENDANCE_USE_STATIC,
    MONGO_ATTENDANCE_COLLECTION,
    MONGO_DB,
    MONGO_TIMEOUT_MS,
    MONGO_URI,
)
from backend.core.attendance_matching import Swipe

logger = logging.getLogger(__name__)

_client = None


def _collection():
    global _client
    from pymongo import MongoClient

    if _client is None:
        _client = MongoClient(MONGO_URI, serverSelectionTimeoutMS=MONGO_TIMEOUT_MS)
    return _client[MONGO_DB][MONGO_ATTENDANCE_COLLECTION]


def parse_log_time(value) -> datetime | None:
    """The log's `time` is either a datetime or a "DD-MM-YYYY HH:MM:SS" string."""
    if isinstance(value, datetime):
        return value.replace(tzinfo=None)
    try:
        return datetime.strptime(str(value).strip(), ATTENDANCE_TIME_FORMAT)
    except ValueError:
        return None


def _day_prefixes(start: datetime, end: datetime):
    """Regexes matching string-typed `time` values for every calendar day in range."""
    day, last = start.date(), end.date()
    prefixes = []
    while day <= last:
        prefixes.append(re.compile("^" + day.strftime("%d-%m-%Y")))
        day += timedelta(days=1)
    return prefixes


def swipe_from_document(doc: dict) -> Swipe | None:
    when = parse_log_time(doc.get("time"))
    log_type = str(doc.get("log_type", "")).strip().lower()
    if when is None or log_type not in ("in", "out"):
        return None
    return Swipe(
        time=when,
        log_type=log_type,
        employee=str(doc.get("employee")) if doc.get("employee") is not None else None,
        employee_name=doc.get("employee_name"),
        device_id=str(doc.get("device_id")) if doc.get("device_id") is not None else None,
    )


def _static_swipes(start: datetime, end: datetime) -> list[Swipe] | None:
    """Swipes from the static TSV file (no MongoDB). The Device ID column (10 = in, 11 = out
    reader) is kept on each swipe but not used to filter."""
    try:
        with open(ATTENDANCE_STATIC_FILE, encoding="utf-8") as handle:
            rows = list(csv.DictReader(handle, delimiter="\t"))
    except OSError as exc:
        logger.warning("Static attendance file unreadable (%s); continuing without attendance data", exc)
        return None

    swipes = (
        swipe_from_document(
            {
                "employee": row.get("Employee"),
                "time": row.get("Time"),
                "log_type": row.get("Log Type"),
                "employee_name": row.get("Employee Name"),
                "device_id": (row.get("Device ID") or row.get("Location / Device ID") or "").strip() or None,
            }
        )
        for row in rows
    )
    return sorted(
        (s for s in swipes if s is not None and start <= s.time <= end and (not ATTENDANCE_DEVICE_IDS or s.device_id in ATTENDANCE_DEVICE_IDS)),
        key=lambda s: s.time,
    )


def fetch_swipes(start: datetime, end: datetime) -> list[Swipe] | None:
    """Every in/out record between start and end (attendance clock) from the
    configured devices, or None if attendance data isn't available."""
    if not ATTENDANCE_ENABLED:
        return None
    if ATTENDANCE_USE_STATIC:
        return _static_swipes(start, end)

    query = {"$or": [{"time": {"$gte": start, "$lte": end}}, {"time": {"$in": _day_prefixes(start, end)}}]}
    if ATTENDANCE_DEVICE_IDS:
        query["device_id"] = {"$in": list(ATTENDANCE_DEVICE_IDS)}

    try:
        documents = list(_collection().find(query))
    except Exception as exc:  # pymongo missing, server down, bad URI, ...
        logger.warning("Attendance lookup failed (%s); continuing without attendance data", exc)
        return None

    swipes = (swipe_from_document(d) for d in documents)
    return sorted((s for s in swipes if s is not None and start <= s.time <= end), key=lambda s: s.time)


def _fetch_checkins(day: str) -> list[dict]:
    """The ERP API's check-in/out records for one day (YYYY-MM-DD)."""
    response = requests.post(
        CHECKIN_API_URL,
        headers={"ngrok-skip-browser-warning": "true"},
        data={"secret_key": CHECKIN_API_KEY, "from_date": day, "to_date": day},
        timeout=90,
    )
    response.raise_for_status()
    records = response.json().get("message")
    return records if isinstance(records, list) else []


def sync_checkins_for_date(day: str) -> dict:
    """Loads one day's check-in/out records from the ERP API and stores them: in MongoDB when
    MONGO_URI is set (upsert on employee + time + device_id, so re-running never duplicates),
    otherwise appended to the static TSV file (skipping rows already there). Never raises -
    a failed sync must not stop the video download; returns {"fetched", "stored", "error"}."""
    result = {"day": day, "fetched": 0, "stored": 0, "error": None}
    if not (CHECKIN_API_URL and CHECKIN_API_KEY):
        result["error"] = "CHECKIN_API_URL / CHECKIN_API_KEY not set"
        return result
    try:
        records = _fetch_checkins(day)
        result["fetched"] = len(records)
        rows = []
        for record in records:
            when = parse_log_time(record.get("time"))
            log_type = str(record.get("log_type", "")).strip().lower()
            if when is None or log_type not in ("in", "out"):
                continue
            rows.append(
                {
                    "employee": record.get("employee"),
                    "time": when,
                    "device_id": str(record.get("device_id") or ""),
                    "employee_name": record.get("employee_name"),
                    "log_type": log_type,
                }
            )
        if MONGO_URI:
            from pymongo import UpdateOne

            operations = [
                UpdateOne(
                    {"employee": r["employee"], "time": r["time"], "device_id": r["device_id"] or None},
                    {"$set": {"employee_name": r["employee_name"], "log_type": r["log_type"]}},
                    upsert=True,
                )
                for r in rows
            ]
            if operations:
                _collection().bulk_write(operations, ordered=False)
            result["stored"] = len(operations)
        elif ATTENDANCE_STATIC_FILE:
            result["stored"] = _append_to_static_file(rows)
    except Exception as exc:  # network, ngrok down, bad key, Mongo unreachable...
        logger.exception("Check-in sync for %s failed", day)
        result["error"] = str(exc)
    logger.info("Check-in sync %s: %s", day, result)
    return result


def _append_to_static_file(rows: list[dict]) -> int:
    """Appends rows not already in the static TSV (same employee + time + device). Returns how many were added."""
    path = Path(ATTENDANCE_STATIC_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    existing, has_header = set(), False
    if path.is_file():
        with open(path, encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle, delimiter="\t"):
                has_header = True
                when = parse_log_time(row.get("Time"))
                existing.add((row.get("Employee"), when, (row.get("Device ID") or "").strip()))
    new = [r for r in rows if (r["employee"], r["time"], r["device_id"]) not in existing]
    with open(path, "a", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter="\t", lineterminator="\n")
        if not has_header:
            writer.writerow(["Employee", "Time", "Device ID", "Log Type", "Employee Name"])
        for r in new:
            writer.writerow(
                [r["employee"], r["time"].strftime(ATTENDANCE_TIME_FORMAT), r["device_id"], r["log_type"].upper(), r["employee_name"]]
            )
    return len(new)


def sync_from_api() -> int:
    """Pulls records from the external attendance API into MongoDB (upsert on
    employee + time + device_id, so re-running never duplicates). Returns how
    many records were written.

    ASSUMPTION: the API answers a GET with a JSON list (or {"data": [...]}) of
    records carrying the fields employee, time, employee_name, device_id and
    log_type. Adjust here once the real response shape is known."""
    from pymongo import UpdateOne

    if not (ATTENDANCE_ENABLED and ATTENDANCE_API_URL):
        return 0

    headers = {"Authorization": f"Bearer {ATTENDANCE_API_TOKEN}"} if ATTENDANCE_API_TOKEN else {}
    response = requests.get(ATTENDANCE_API_URL, headers=headers, timeout=60)
    response.raise_for_status()
    payload = response.json()
    records = payload.get("data", []) if isinstance(payload, dict) else payload

    operations = []
    for record in records:
        when = parse_log_time(record.get("time"))
        log_type = str(record.get("log_type", "")).strip().lower()
        if when is None or log_type not in ("in", "out"):
            continue
        key = {"employee": record.get("employee"), "time": when, "device_id": record.get("device_id")}
        values = {"employee_name": record.get("employee_name"), "log_type": log_type}
        operations.append(UpdateOne(key, {"$set": values}, upsert=True))

    if operations:
        _collection().bulk_write(operations, ordered=False)
    logger.info("Attendance sync wrote %d record(s)", len(operations))
    return len(operations)
