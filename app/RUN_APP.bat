@echo off
setlocal EnableExtensions
cd /d "%~dp0"
title JIMAT STUDIO V4

if not exist ".venv\Scripts\python.exe" (
    echo Environment belum terpasang.
    echo Menjalankan setup otomatis...
    call "%~dp0SETUP_ENV.bat"
    if errorlevel 1 exit /b 1
)

echo Memeriksa kompatibilitas Python environment...
".venv\Scripts\python.exe" -m pip install "setuptools<82" --disable-pip-version-check
if errorlevel 1 (
    echo Gagal memperbaiki setuptools.
    pause
    exit /b 1
)

".venv\Scripts\python.exe" -c "import PySide6, numpy, soundfile, voxcpm" >nul 2>nul
if errorlevel 1 (
    echo Dependency belum lengkap. Menjalankan perbaikan dependency...
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo Gagal memasang dependency.
        pause
        exit /b 1
    )
    rem Pastikan setuptools tetap kompatibel setelah requirements selesai.
    ".venv\Scripts\python.exe" -m pip install "setuptools<82" --disable-pip-version-check
    if errorlevel 1 (
        echo Gagal mengunci setuptools kompatibel.
        pause
        exit /b 1
    )
)

echo.
echo Memeriksa versi Torch...
".venv\Scripts\python.exe" -c "import torch; print('Torch:', torch.__version__); print('CUDA:', torch.version.cuda); print('CUDA available:', torch.cuda.is_available())"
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
