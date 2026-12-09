@echo off
setlocal enabledelayedexpansion
chcp 65001 >nul
title JIMAT 310 - Dual-Mode Video Cutter

set "PYTHONIOENCODING=utf-8"
set "PYTHONUTF8=1"

for %%I in ("%~dp0.") do set "script_dir=%%~fI"
cd /d "%script_dir%"
set "input_dir=%script_dir%\01_INPUT"
set "app_dir=%script_dir%\app"

set "dry_run=0"
for %%A in (%*) do (
    if /i "%%~A"=="--dry-run" set "dry_run=1"
)

set "PY_EXE="
if exist "%app_dir%\.venv\Scripts\python.exe" (
    set "PY_EXE=%app_dir%\.venv\Scripts\python.exe"
) else (
    where python >nul 2>&1
    if not errorlevel 1 set "PY_EXE=python"
)

if not defined PY_EXE (
    echo [ERROR] Python tidak ditemukan di .venv maupun PATH.
    if "%dry_run%"=="0" pause
    exit /b 1
)

"%PY_EXE%" "%app_dir%\core\video_cutter.py" --input "%input_dir%" %*
set "ERR=!ERRORLEVEL!"
if "%dry_run%"=="0" (
    echo.
    pause
)
exit /b %ERR%
