"""Loads one day's check-in/out records from the ERP API into the attendance store
(MongoDB if MONGO_URI is set, else backend/data/static_attendance.tsv).

    venv\Scripts\python -m scripts.sync_checkins 2026-11-27
    venv\Scripts\python -m scripts.sync_checkins            # yesterday
"""
import sys
from datetime import date, timedelta

from backend.services.attendance_service import sync_checkins_for_date

day = sys.argv[1] if len(sys.argv) > 1 else (date.today() - timedelta(days=1)).strftime("%Y-%m-%d")
print(sync_checkins_for_date(day))
