# Downloads one day's NVR footage for a time window.
#   powershell -File scripts\download_window.ps1                       (yesterday 12:00-15:00)
#   powershell -File scripts\download_window.ps1 -Day 2026-11-24 -From 12:00:00 -To 15:00:00 -Rows 3
param(
    [string]$Day = (Get-Date).AddDays(-1).ToString("yyyy-MM-dd"),
    [string]$From = "12:00:00",
    [string]$To = "15:00:00",
    [int]$Rows = 3,
    [string]$Headless = "false"
)
$env:NVR_TARGET_DATE = $Day
$env:NVR_START_TIME = $From
$env:NVR_END_TIME = $To
$env:NVR_ROWS_TO_DOWNLOAD = "$Rows"
$env:NVR_HEADLESS = $Headless
Set-Location (Split-Path $PSScriptRoot -Parent)
venv\Scripts\python -W ignore -m scripts.nvr_download
Get-ChildItem "$HOME\$Day" -ErrorAction SilentlyContinue | Select-Object Name, Length, LastWriteTime
