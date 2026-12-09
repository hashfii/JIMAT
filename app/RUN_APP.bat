@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
cd /d "%~dp0"
title JIMAT STUDIO V4

set "PYTHONIOENCODING=utf-8"
set "PYTHONUTF8=1"

if not exist ".venv\Scripts\python.exe" (
    echo Environment belum terpasang.
    echo Menjalankan setup otomatis Setup.bat...
    call "%~dp0..\Setup.bat" --no-pause
    if errorlevel 1 exit /b 1
)

".venv\Scripts\python.exe" -c "import pkg_resources, PySide6, numpy, soundfile, librosa, voxcpm, torch, pypdf, openpyxl, yaml" >nul 2>&1
if not errorlevel 1 goto :env_ready

echo Dependency belum lengkap atau setuptools perlu disesuaikan. Memperbaiki...
set "JIMAT_TORCH_PIN=%TEMP%\jimat_run_torch_pin.txt"
if exist "%JIMAT_TORCH_PIN%" del /f /q "%JIMAT_TORCH_PIN%" >nul 2>&1
".venv\Scripts\python.exe" -c "import os, pathlib, torch; pathlib.Path(os.environ['JIMAT_TORCH_PIN']).write_text('torch==' + torch.__version__ + '\n', encoding='utf-8')" >nul 2>&1

if exist "%JIMAT_TORCH_PIN%" (
    ".venv\Scripts\python.exe" -m pip install --upgrade --upgrade-strategy only-if-needed -c "%JIMAT_TORCH_PIN%" -r requirements.txt
) else (
    echo PyTorch belum terpasang; menjalankan Setup.bat otomatis...
    call "%~dp0..\Setup.bat" --no-pause
    exit /b !ERRORLEVEL!
)
if errorlevel 1 (
    if exist "%JIMAT_TORCH_PIN%" del /f /q "%JIMAT_TORCH_PIN%" >nul 2>&1
    echo Gagal memasang dependency. Jalankan Setup.bat di folder utama.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m pip install --upgrade "setuptools>=77.0.3,<82" --disable-pip-version-check
if exist "%JIMAT_TORCH_PIN%" del /f /q "%JIMAT_TORCH_PIN%" >nul 2>&1
if errorlevel 1 (
    echo Gagal mengunci setuptools kompatibel.
    pause
    exit /b 1
)

:env_ready
echo.
echo Memeriksa versi Torch...
".venv\Scripts\python.exe" -c "import torch; print('Torch:', torch.__version__, '| CUDA:', torch.version.cuda, '| CUDA available:', torch.cuda.is_available())"
if errorlevel 1 (
    echo Torch tidak dapat di-load.
    pause
    exit /b 1
)

echo.
echo Menjalankan JIMAT STUDIO V4...
".venv\Scripts\python.exe" app.py
set "ERR=%ERRORLEVEL%"
if not "%ERR%"=="0" (
    echo.
    echo JIMAT STUDIO berhenti dengan kode %ERR%.
    pause
)
exit /b %ERR%
