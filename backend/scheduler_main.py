"""Standalone scheduler process (production).

Runs the same APScheduler jobs the API process can run in-process, but as its own
container so scaling the API to several replicas never fires the nightly NVR
download twice. Run with NVR_SCHEDULER_ENABLED=false on the API:

    python -m backend.scheduler_main
"""

import logging
import signal
import threading

from backend.logging_setup import add_file_handler
from backend.scheduler import shutdown_scheduler, start_scheduler

logger = logging.getLogger("backend.scheduler_main")


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    add_file_handler(logging.getLogger("backend"))
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    start_scheduler()
    logger.info("Scheduler running")
    stop.wait()
    shutdown_scheduler()


if __name__ == "__main__":
    main()
