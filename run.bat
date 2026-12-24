@echo off
chcp 65001 >nul
cd /d "%~dp0"
title AutoTT - YouTube Channel to TikTok Studio Turbo

set "PY_EXE="
if exist "%~dp0.venv\Scripts\python.exe" (
    set "PY_EXE=%~dp0.venv\Scripts\python.exe"
) else if exist "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" (
    set "PY_EXE=%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
) else if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" (
    set "PY_EXE=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
) else (
    where python >nul 2>nul
    if %ERRORLEVEL% EQU 0 set "PY_EXE=python"
)

if "%PY_EXE%"=="" (
    echo [LOI] Chua tim thay Python! Vui long chay install.bat truoc.
    pause
    exit /b 1
)

echo Dang khoi dong AutoTT...
"%PY_EXE%" main.py
if %ERRORLEVEL% NEQ 0 (
    echo [ERROR] Co loi xay ra khi chay ung dung! Kiem tra thu muc temp\ de xem chi tiet.
    pause
)
