@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
cd /d "%~dp0"
title Cai dat AutoTT

echo ==================================================
echo   AutoTT - Cai dat tu dong tren may moi
echo ==================================================
echo.

call :find_python
if not defined BASE_PY (
    echo [1/5] Khong tim thay Python 3.11+. Dang cai Python 3.13.1...
    call :install_python
    call :find_python
)

if not defined BASE_PY (
    echo [LOI] Khong the cai dat Python tu dong.
    echo       Vui long cai Python 3.11+ thu cong tai: https://www.python.org/downloads/
    pause
    exit /b 1
)
echo [OK] Su dung Python: !BASE_PY!

echo.
echo [2/5] Khoi tao moi truong ao .venv...
if not exist ".venv\Scripts\python.exe" (
    "!BASE_PY!" -m venv .venv
    if errorlevel 1 (
        echo [LOI] Khong tao duoc .venv!
        pause
        exit /b 1
    )
)

echo.
echo [3/5] Cai dat thu vien Python tu requirements.txt...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check --upgrade pip
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 (
    echo [LOI] Cai dat thu vien that bai! Kiem tra ket noi mang roi thu lai.
    pause
    exit /b 1
)

echo.
echo [4/5] Kiem tra FFmpeg...
set "NEED_FFMPEG=1"
if exist "%~dp0bin\ffmpeg.exe" if exist "%~dp0bin\ffprobe.exe" set "NEED_FFMPEG=0"
if exist "C:\ffmpeg\bin\ffmpeg.exe" if exist "C:\ffmpeg\bin\ffprobe.exe" set "NEED_FFMPEG=0"
if "!NEED_FFMPEG!"=="1" (
    for /f "delims=" %%F in ('where ffmpeg 2^>nul') do (
        if exist "%%~dpFffprobe.exe" set "NEED_FFMPEG=0"
    )
)
if "!NEED_FFMPEG!"=="1" (
    echo Khong tim thay FFmpeg tren may. Dang tai FFmpeg Essentials vao thu muc bin...
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\download_ffmpeg.ps1" -OutDir "%~dp0bin"
    if errorlevel 1 (
        echo [CANH BAO] Khong tai duoc FFmpeg tu dong.
        echo            Vui long cai FFmpeg thu cong va them vao PATH, hoac copy ffmpeg.exe/ffprobe.exe vao thu muc bin.
    ) else (
        echo [OK] Da cai FFmpeg vao thu muc bin.
    )
) else (
    echo [OK] Da co FFmpeg tren may.
)

echo.
echo [5/5] Khoi tao CSDL SQLite va kiem tra Deno...
".venv\Scripts\python.exe" -c "from data.db_manager import db_manager; from core.yt_downloader import ensure_deno_binary; ensure_deno_binary(); print('AutoTT san sang!')"
if errorlevel 1 (
    echo [CANH BAO] Khoi tao CSDL/Deno gap loi. Tool van co the tu khoi tao o lan chay dau.
)

echo.
echo ==================================================
echo   HOAN TAT! Chay run.bat de mo AutoTT.
echo ==================================================
pause
exit /b 0

:find_python
set "BASE_PY="
for %%P in (
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
    "C:\Python313\python.exe"
    "C:\Python312\python.exe"
    "C:\Python311\python.exe"
) do (
    if not defined BASE_PY if exist "%%~P" call :test_python "%%~P"
)
if not defined BASE_PY (
    for /f "delims=" %%P in ('py -3 -c "import sys; print(sys.executable)" 2^>nul') do (
        if not defined BASE_PY call :test_python "%%P"
    )
)
if not defined BASE_PY (
    for /f "delims=" %%P in ('where python 2^>nul') do (
        if not defined BASE_PY call :test_python "%%P"
    )
)
exit /b 0

:test_python
if "%~1"=="" exit /b 0
"%~1" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
if not errorlevel 1 set "BASE_PY=%~1"
exit /b 0

:install_python
set "PY_INSTALLER=%TEMP%\python-3.13.1-amd64.exe"
where curl.exe >nul 2>nul
if errorlevel 1 (
    echo [LOI] Khong tim thay curl.exe de tai Python.
    exit /b 1
)
curl.exe -L --fail --retry 3 --progress-bar -o "!PY_INSTALLER!" "https://www.python.org/ftp/python/3.13.1/python-3.13.1-amd64.exe"
if errorlevel 1 (
    echo [LOI] Tai Python that bai.
    exit /b 1
)
echo Dang cai dat Python 3.13.1 (che do nguoi dung)...
start "" /wait "!PY_INSTALLER!" /quiet InstallAllUsers=0 PrependPath=1 Include_pip=1 Include_launcher=1 Include_test=0
del /q "!PY_INSTALLER!" >nul 2>nul
exit /b 0
