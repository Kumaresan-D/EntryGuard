"""HTTP routes for the NVR download-then-upload pipeline."""

from datetime import date, timedelta

from fastapi import APIRouter, HTTPException, Query

from backend.services.nvr_service import DateNotFoundError, get_violation_images_for_date, get_violation_report
from backend.worker.nvr_tasks import run_nvr_download_task

router = APIRouter(prefix="/nvr", tags=["nvr"])


@router.post("/download")
def trigger_nvr_download():
    """Triggers scripts/nvr_download.py's browser automation asynchronously,
    then automatically collects and processes whatever the NVR saved locally
    config.NVR_UPLOAD_DELAY_SECONDS later (default 2 hours)."""
    result = run_nvr_download_task.apply_async()
    return {"task_id": result.id, "status": "triggered"}


@router.get("/images/{target_date}")
def get_violation_images(target_date: str):
    """Returns every violation screenshot produced from videos downloaded on
    target_date (YYYY-MM-DD, matching the NVR's own download folder naming).

    Each entry's job_id/index can be fetched as an actual image via the
    existing GET /jobs/{job_id}/violations/{index}/screenshot endpoint.
    """
    try:
        images = get_violation_images_for_date(target_date)
    except DateNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))

    return {"date": target_date, "count": len(images), "images": images}


@router.get("/violations")
def get_violations(
    date_: date | None = Query(None, alias="date", description="Video date YYYY-MM-DD (the day recorded, i.e. the day before processing). Alone = one day."),
    from_date: date | None = Query(None, description="Start of a date range (inclusive)"),
    to_date: date | None = Query(None, description="End of a date range (inclusive)"),
):
    """Violations (screenshot URL + reason) for videos recorded on a date or date range.
    Dates are the VIDEO dates - the nightly run processes yesterday's footage. Days with
    no violations / no processed videos contribute nothing."""
    start = from_date or date_
    end = to_date or date_ or start
    if start is None:
        raise HTTPException(status_code=422, detail="Give date=YYYY-MM-DD, or from_date and to_date")
    if end < start or (end - start).days > 31:
        raise HTTPException(status_code=422, detail="to_date must be >= from_date, range at most 31 days")
    violations, pending, days = [], 0, 0
    for n in range((end - start).days + 1):
        day = (start + timedelta(days=n)).isoformat()
        try:
            report = get_violation_report(day)
        except DateNotFoundError:
            continue
        days += 1
        violations += report["violations"]
        pending += report["pending_jobs"]
    return {"from_date": start.isoformat(), "to_date": end.isoformat(), "days_processed": days,
            "pending_jobs": pending, "count": len(violations), "violations": violations}
