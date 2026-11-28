"""File logging: one file per day, <repo>/logs/entryguard-YYYY-MM-DD.log.

Shared by the API and the Celery worker (each process attaches the handler to
its root logger), so both write to the same day's file.
"""

import logging
import threading
from datetime import date

from backend.config import LOG_DIR

_FORMAT = "%(asctime)s %(levelname)s [%(name)s] %(message)s"


class DailyFileHandler(logging.Handler):
    """Writes to a new file each day (named by date): the file is picked by
    today's date on every record. Append mode lets the API and worker
    processes share a file."""

    def __init__(self):
        super().__init__()
        self._day = None
        self._stream = None
        self._file_lock = threading.Lock()

    def emit(self, record):
        try:
            message = self.format(record) + "\n"
            with self._file_lock:
                today = date.today()
                if today != self._day or self._stream is None:
                    if self._stream is not None:
                        self._stream.close()
                    LOG_DIR.mkdir(parents=True, exist_ok=True)
                    self._stream = open(LOG_DIR / f"entryguard-{today.isoformat()}.log", "a", encoding="utf-8")
                    self._day = today
                self._stream.write(message)
                self._stream.flush()
        except Exception:  # noqa: BLE001 - logging must never break a job
            self.handleError(record)


def add_file_handler(logger: logging.Logger) -> None:
    """Attach the daily file handler to `logger` once (safe to call repeatedly)."""
    node = logger
    while node is not None:  # already covered by this logger or a parent: would double every line
        if any(isinstance(h, DailyFileHandler) for h in node.handlers):
            return
        node = node.parent
    handler = DailyFileHandler()
    handler.setFormatter(logging.Formatter(_FORMAT))
    logger.addHandler(handler)
    if logger.level == logging.NOTSET or logger.level > logging.INFO:
        logger.setLevel(logging.INFO)
