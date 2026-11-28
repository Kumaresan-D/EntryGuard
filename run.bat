@echo off
setlocal enabledelayedexpansion
REM ============================================================================
REM EntryGuard - one script that sets up and runs everything.
REM
REM   run.bat            install what is missing, fine-tune if no model yet, start all
REM   run.bat train      same, but ALWAYS re-run the hand-classifier fine-tuning
REM   run.bat setup      only install / prepare, do not start the services
REM
REM Steps, in order (each is skipped when already done):
REM   1. create venv\ and install requirements.txt  - re-runs when requirements.txt changes
REM   2. install the Playwright browser (NVR download)
REM   3. export the OpenVINO model
REM   4. fine-tune the hand classifier -> models\hand_classifier.pt
REM      needs storage\hand_dataset\train + val folders; set HAND_DATASET to use another
REM   5. install ngrok if missing, then start API, worker, scheduler, frontend and
REM      the ngrok tunnel, one window each
REM
REM .env values used here: NGROK_DOMAIN (reserved domain, full URL) and
REM NGROK_AUTHTOKEN (one-time, registered automatically).
REM Run from anywhere - it cd's to its own folder first.
REM ============================================================================

cd /d "%~dp0"

set "MODE=%~1"
set "PY=venv\Scripts\python.exe"
if "%HAND_EPOCHS%"=="" set "HAND_EPOCHS=5"

REM ---------------------------------------------------------------- 1. venv + packages
if not exist "%PY%" (
    echo [1/5] Creating virtual environment...
    python -m venv venv
    if errorlevel 1 (
        echo Could not create venv - install Python 3.11+ and make sure "python" is on PATH.
        pause
        exit /b 1
    )
)

set "REQ_HASH="
for /f "skip=1 delims=" %%H in ('certutil -hashfile requirements.txt MD5') do if not defined REQ_HASH set "REQ_HASH=%%H"
set "OLD_HASH="
if exist "venv\.requirements.md5" set /p OLD_HASH=<"venv\.requirements.md5"
if not "!REQ_HASH!"=="!OLD_HASH!" (
    echo [1/5] Installing packages from requirements.txt - this can take a while...
    "%PY%" -m pip install --upgrade pip
    "%PY%" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo Package install failed - fix the error above and run again.
        pause
        exit /b 1
    )
    >"venv\.requirements.md5" echo !REQ_HASH!
) else (
    echo [1/5] Packages up to date.
)

REM ---------------------------------------------------------------- 2. Playwright browser
if not exist "venv\.playwright_installed" (
    echo [2/5] Installing the Playwright browser for the NVR download...
    "%PY%" -m playwright install chromium
    if not errorlevel 1 >"venv\.playwright_installed" echo ok
) else (
    echo [2/5] Playwright browser already installed.
)

REM ---------------------------------------------------------------- 3. OpenVINO model
if not exist "yolov8s_openvino_model" (
    echo [3/5] Exporting the OpenVINO model...
    "%PY%" -m scripts.export_model
) else (
    echo [3/5] OpenVINO model already exported.
)

REM ---------------------------------------------------------------- 4. fine-tune
if not exist "models" mkdir models
set "DO_TRAIN="
if /i "%MODE%"=="train" set "DO_TRAIN=1"
if not exist "models\hand_classifier.pt" set "DO_TRAIN=1"

if defined DO_TRAIN (
    echo [4/5] Fine-tuning hand detector + classifier for %HAND_EPOCHS% epochs...
    set "CLS_ARG="
    if defined HAND_DATASET set "CLS_ARG=--classifier-data %HAND_DATASET%"
    "%PY%" -m scripts.finetune_all --steps hand,classifier --epochs %HAND_EPOCHS% !CLS_ARG!
    if errorlevel 1 echo Fine-tuning failed - continuing without a new model.
) else (
    echo [4/5] models\hand_classifier.pt exists - skipping fine-tuning. Use "run.bat train" to redo it.
)

if /i "%MODE%"=="setup" (
    echo Setup finished.
    exit /b 0
)

REM ---------------------------------------------------------------- 5. ngrok + services
echo [5/5] Starting services...

set "NGROK_DOMAIN="
set "NGROK_AUTHTOKEN="
set "NGROK_FRONTEND_DOMAIN="
set "NGROK_FRONTEND_AUTH="
if exist ".env" (
    for /f "usebackq eol=# tokens=1,* delims==" %%A in (".env") do (
        if /i "%%A"=="NGROK_DOMAIN" set "NGROK_DOMAIN=%%B"
        if /i "%%A"=="NGROK_AUTHTOKEN" set "NGROK_AUTHTOKEN=%%B"
        if /i "%%A"=="NGROK_FRONTEND_DOMAIN" set "NGROK_FRONTEND_DOMAIN=%%B"
        if /i "%%A"=="NGROK_FRONTEND_AUTH" set "NGROK_FRONTEND_AUTH=%%B"
    )
)

REM Install ngrok on first run if it is not on PATH (winget ships with Windows 10/11).
where ngrok >nul 2>nul
if errorlevel 1 (
    echo ngrok not found - installing with winget...
    winget install -e --id ngrok.ngrok --accept-package-agreements --accept-source-agreements
    REM A fresh install is not on this window's PATH yet; look in the usual winget locations.
    if exist "%LOCALAPPDATA%\Microsoft\WinGet\Links\ngrok.exe" set "PATH=%PATH%;%LOCALAPPDATA%\Microsoft\WinGet\Links"
)

where ngrok >nul 2>nul
if not errorlevel 1 (
    if defined NGROK_AUTHTOKEN (
        ngrok config add-authtoken !NGROK_AUTHTOKEN! >nul 2>nul
    )
)

REM The scheduler runs in its own window, so switch it off inside the API process
REM (otherwise the nightly NVR job would be registered twice).
REM --host 0.0.0.0 so Swagger is reachable from the LAN at http://<this-pc-ip>:8000/docs
start "EntryGuard - API" cmd /k "set NVR_SCHEDULER_ENABLED=false&& venv\Scripts\python -m uvicorn backend.main:app --host 0.0.0.0 --port 8000 --reload"

REM Keep this at 1 while Celery uses the filesystem broker (config.py): with several
REM workers each one picks up the same job. Raise it only after switching to Redis.
if "%ENTRYGUARD_WORKERS%"=="" set "ENTRYGUARD_WORKERS=1"
for /l %%N in (1,1,%ENTRYGUARD_WORKERS%) do (
    start "EntryGuard - Worker %%N" cmd /k "venv\Scripts\celery -A backend.celery_app worker --loglevel=info --pool=solo -n worker%%N@%%h"
)

start "EntryGuard - Scheduler" cmd /k "venv\Scripts\python -m backend.scheduler_main"
start "EntryGuard - Frontend" cmd /k "venv\Scripts\streamlit run frontend/app.py"

where ngrok >nul 2>nul
if errorlevel 1 (
    echo.
    echo ngrok could not be installed - nothing is published. Install it manually:
    echo winget install ngrok.ngrok, then re-run this script.
    goto :done
)

REM One ngrok agent publishes BOTH the API ^(8000^) and the Streamlit UI ^(8501^): a free
REM account only allows one agent session, so two separate "ngrok http" windows would
REM fight over it. The endpoints are written to storage\ngrok_endpoints.yml and merged
REM with your normal ngrok config ^(which holds the authtoken^).
REM   NGROK_DOMAIN           reserved domain for the API  ^(free accounts get one^)
REM   NGROK_FRONTEND_DOMAIN  second domain for the UI - unset = ngrok picks a URL
REM   NGROK_FRONTEND_AUTH    user:password - puts a login in front of the UI
set "NGROK_CFG=storage\ngrok_endpoints.yml"
if not exist "storage" mkdir storage
> "%NGROK_CFG%" echo version: 3
>> "%NGROK_CFG%" echo endpoints:
>> "%NGROK_CFG%" echo   - name: api
if defined NGROK_DOMAIN >> "%NGROK_CFG%" echo     url: !NGROK_DOMAIN!
>> "%NGROK_CFG%" echo     upstream:
>> "%NGROK_CFG%" echo       url: 8000
>> "%NGROK_CFG%" echo   - name: frontend
if defined NGROK_FRONTEND_DOMAIN >> "%NGROK_CFG%" echo     url: !NGROK_FRONTEND_DOMAIN!
>> "%NGROK_CFG%" echo     upstream:
>> "%NGROK_CFG%" echo       url: 8501
if defined NGROK_FRONTEND_AUTH (
    >> "%NGROK_CFG%" echo     traffic_policy:
    >> "%NGROK_CFG%" echo       on_http_request:
    >> "%NGROK_CFG%" echo         - actions:
    >> "%NGROK_CFG%" echo             - type: basic-auth
    >> "%NGROK_CFG%" echo               config:
    >> "%NGROK_CFG%" echo                 credentials:
    >> "%NGROK_CFG%" echo                   - !NGROK_FRONTEND_AUTH!
)

start "EntryGuard - ngrok" cmd /k "ngrok start --all --config "%LOCALAPPDATA%\ngrok\ngrok.yml" --config "%NGROK_CFG%""
if defined NGROK_DOMAIN (echo API published at !NGROK_DOMAIN!) else (echo API published on a random ngrok URL - see the ngrok window.)
if defined NGROK_FRONTEND_DOMAIN (echo UI  published at !NGROK_FRONTEND_DOMAIN!) else (echo UI  published on the URL shown in the ngrok window.)
if not defined NGROK_FRONTEND_AUTH echo WARNING: the UI has no login - set NGROK_FRONTEND_AUTH=user:password in .env.
:done
endlocal
