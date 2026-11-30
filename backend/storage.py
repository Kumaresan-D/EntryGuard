"""Filesystem paths for uploaded videos and violation screenshots."""

import shutil
from datetime import date, datetime, timedelta
from pathlib import Path

from backend.config import NVR_DOWNLOAD_SOURCE_DIR, NVR_VIDEOS_DIR, PREVIEW_DIR, UPLOAD_DIR, VIOLATIONS_DIR


def preview_path_for(job_id: str) -> Path:
    return PREVIEW_DIR / f"{job_id}.jpg"


def ensure_storage_dirs() -> None:
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
    VIOLATIONS_DIR.mkdir(parents=True, exist_ok=True)
    NVR_VIDEOS_DIR.mkdir(parents=True, exist_ok=True)


def nvr_videos_folder_for(date_str: str) -> Path:
    """The dedicated folder (NVR_VIDEOS_DIR/<date>) a date's videos are processed from."""
    return NVR_VIDEOS_DIR / date_str


def stage_nvr_downloads(date_str: str, extensions: set[str]) -> tuple[Path, list[str]]:
    """Moves the video files the NVR saved for date_str out of
    NVR_DOWNLOAD_SOURCE_DIR/<date> into the dedicated nvr_videos_folder_for(date_str).

    Returns (dedicated folder, names of files that couldn't be moved). A file
    still being written by the NVR is locked on Windows and fails to move; it
    is left where it is and reported rather than failing the whole batch.
    Safe to call again: files already moved are simply not in the source.
    """
    dest = nvr_videos_folder_for(date_str)
    dest.mkdir(parents=True, exist_ok=True)

    skipped = []
    source = NVR_DOWNLOAD_SOURCE_DIR / date_str
    # NVR saving straight into the dedicated folder (same path): nothing to move.
    if source.is_dir() and source.resolve() != dest.resolve():
        for path in sorted(source.iterdir()):
            if path.suffix.lower() not in extensions:
                continue
            try:
                shutil.move(str(path), str(dest / path.name))
            except OSError:
                skipped.append(path.name)
    return dest, skipped


def purge_old_nvr_videos(retention_days: int, extensions: set[str], today: date | None = None) -> list[Path]:
    """Deletes video files from NVR_VIDEOS_DIR/<date> folders whose <date> is
    more than retention_days before today. Returns the deleted paths.

    Age comes from the folder's date name, not file mtimes (the move into the
    dedicated folder can touch those). Only video files are removed - the
    date folder and its upload_log.json stay, so GET /nvr/images/{date} still
    resolves. Folders not named YYYY-MM-DD are ignored.
    """
    if retention_days <= 0 or not NVR_VIDEOS_DIR.is_dir():
        return []

    cutoff = (today or date.today()) - timedelta(days=retention_days)
    deleted = []
    for folder in NVR_VIDEOS_DIR.iterdir():
        try:
            folder_date = datetime.strptime(folder.name, "%Y-%m-%d").date()
        except ValueError:
            continue
        if not folder.is_dir() or folder_date >= cutoff:
            continue
        for path in folder.iterdir():
            if path.suffix.lower() in extensions:
                try:
                    path.unlink()
                    deleted.append(path)
                except OSError:
                    pass  # in use right now - the next daily run retries
    return deleted


def input_path_for(job_id: str, filename: str) -> Path:
    suffix = Path(filename).suffix or ".mp4"
    return UPLOAD_DIR / f"{job_id}{suffix}"


def violation_screenshot_path_for(job_id: str, index: int) -> Path:
    return VIOLATIONS_DIR / f"{job_id}_{index}.jpg"


def passage_sheet_path_for(job_id: str, index: int) -> Path:
    # Contact sheet of the seconds before a passage, for the AI review; deleted once reviewed.
    return VIOLATIONS_DIR / f"{job_id}-sheet-{index}.jpg"


def passage_screenshot_path_for(job_id: str, index: int) -> Path:
    # One frame per passage (taken when its first person enters the zone), kept until the final
    # verdict: attendance can turn any passage into a violation after the video pass is over.
    # "-passage-" (not "_") so find_violation_screenshots' "<job_id>_*.jpg" glob never picks these up.
    return VIOLATIONS_DIR / f"{job_id}-passage-{index}.jpg"


def restricted_screenshot_path_for(job_id: str, index: int) -> Path:
    # "-area-" (not "_") so find_violation_screenshots' "<job_id>_*.jpg" glob never picks these up.
    return VIOLATIONS_DIR / f"{job_id}-area-{index}.jpg"


def find_violation_screenshots(job_id: str) -> list[Path]:
    """Returns every saved violation screenshot for a job, sorted by index."""
    return sorted(VIOLATIONS_DIR.glob(f"{job_id}_*.jpg"), key=lambda p: int(p.stem.rsplit("_", 1)[-1]))
