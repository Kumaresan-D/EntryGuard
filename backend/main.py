"""FastAPI entry point: mounts routers, ensures storage dirs exist.

Run via: venv\\Scripts\\python -m uvicorn backend.main:app --reload
"""

import logging
import secrets
import time
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import RedirectResponse

from backend.config import API_KEY, NVR_SCHEDULER_ENABLED
from backend.routes.jobs import router as jobs_router
from backend.routes.nvr import router as nvr_router
from backend.logging_setup import add_file_handler
from backend.scheduler import shutdown_scheduler, start_scheduler
from backend.storage import ensure_storage_dirs


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if NVR_SCHEDULER_ENABLED:
        start_scheduler()
    yield
    shutdown_scheduler()


logger = logging.getLogger(__name__)

def require_api_key(x_api_key: str | None = Header(None)) -> None:
    if API_KEY and not (x_api_key and secrets.compare_digest(x_api_key, API_KEY)):
        raise HTTPException(status_code=401, detail="Invalid or missing X-API-Key")


app = FastAPI(title="EntryGuard Person Detection API", lifespan=lifespan)

ensure_storage_dirs()
add_file_handler(logging.getLogger("backend"))
app.include_router(jobs_router, dependencies=[Depends(require_api_key)])
app.include_router(nvr_router, dependencies=[Depends(require_api_key)])


@app.get("/health", include_in_schema=False)
def health():
    """Liveness probe for Docker/load balancers (no auth, no dependencies)."""
    return {"status": "ok"}


@app.middleware("http")
async def log_requests(request, call_next):
    """Log every API call (method, path, status, time). The 1-second status/preview
    polls from the UI are skipped so they don't drown out everything else."""
    started = time.perf_counter()
    response = await call_next(request)
    path = request.url.path
    is_poll = request.method == "GET" and ((path.count("/") == 2 and path.startswith("/jobs/")) or path.endswith("/preview"))
    if not is_poll:
        logger.info("%s %s -> %s (%.0f ms)", request.method, path, response.status_code, (time.perf_counter() - started) * 1000)
    return response


@app.get("/", include_in_schema=False)
def root():
    """Swagger is the front door: run.bat's ngrok tunnel publishes this API
    (port 8000, not the Streamlit UI on 8501), so opening the tunnel's bare
    URL should land on the interactive docs rather than a bare 404."""
    return RedirectResponse("/docs")
