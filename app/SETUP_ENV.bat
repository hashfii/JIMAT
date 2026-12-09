@echo off
setlocal EnableExtensions
cd /d "%~dp0"

echo ============================================
echo     JIMAT STUDIO V4 - SETUP ENVIRONMENT
echo ============================================
echo.

where py >nul 2>nul
if errorlevel 1 (
    echo Python Launcher ^(py^) tidak ditemukan.
    echo Install Python 3.10, 3.11, atau 3.12 64-bit lalu ulangi.
    pause
    exit /b 1
)

py -3.12 -c "import sys; print(sys.version)" >nul 2>nul
if not errorlevel 1 (
    set "PY=py -3.12"
    goto :python_ok
)

py -3.11 -c "import sys; print(sys.version)" >nul 2>nul
if not errorlevel 1 (
    set "PY=py -3.11"
    goto :python_ok
)

py -3.10 -c "import sys; print(sys.version)" >nul 2>nul
if not errorlevel 1 (
    set "PY=py -3.10"
    goto :python_ok
)

echo Python 3.10/3.11/3.12 tidak ditemukan.
echo Install Python 3.10-3.12 64-bit, lalu ulangi setup.
pause
exit /b 1

:python_ok
if not exist ".venv\Scripts\python.exe" (
    echo Membuat virtual environment...
    %PY% -m venv .venv
)

call ".venv\Scripts\activate.bat"

echo.
echo Menyiapkan installer tools yang kompatibel...
python -m pip install --upgrade pip
python -m pip install "setuptools<82" wheel
if errorlevel 1 (
    echo Gagal menyiapkan setuptools yang kompatibel.
    pause
    exit /b 1
)

echo.
echo Memasang PyTorch CUDA...
python -m pip install torch --index-url https://download.pytorch.org/whl/cu128
if errorlevel 1 (
    echo Gagal memasang PyTorch CUDA.
    pause
    exit /b 1
)

echo.
echo Memasang dependency JIMAT BUNSHIN...
python -m pip install -r requirements.txt
if errorlevel 1 (
    echo Gagal memasang dependency.
    pause
    exit /b 1
)

echo.
echo Mengunci setuptools agar tidak bentrok dengan Torch...
python -m pip install "setuptools<82"
if errorlevel 1 (
    echo Gagal mengunci setuptools kompatibel.
    pause
    exit /b 1
)

echo.
echo ============================================
echo SETUP SELESAI
echo Jalankan START_JIMAT_STUDIO.bat di folder utama
echo ============================================
pause
