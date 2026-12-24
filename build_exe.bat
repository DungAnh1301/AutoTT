@echo off
chcp 65001 >nul
cd /d "%~dp0"
title AutoTT - Dong goi EXE & Xuat ra Desktop

set "PY_EXE="
if exist "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" (
    set "PY_EXE=%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
) else if exist "%~dp0.venv\Scripts\python.exe" (
    set "PY_EXE=%~dp0.venv\Scripts\python.exe"
) else (
    set "PY_EXE=python"
)

echo [1/4] Xoa thu muc build/dist cu...
if exist "build" rd /s /q "build"
if exist "dist\AutoTT" rd /s /q "dist\AutoTT"

echo [2/4] Dong goi AutoTT.exe voi PyInstaller...
"%PY_EXE%" -m PyInstaller --noconfirm --clean AutoTT.spec
if %ERRORLEVEL% NEQ 0 (
    echo [LOI] Dong goi that bai!
    pause
    exit /b %ERRORLEVEL%
)

echo [3/4] Sao chep tai nguyen runtime (bin/deno.exe, proxy_engine, config, countries)...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0stage_dist.ps1"

echo [4/4] Hoan tat dong goi & tao bieu tuong AutoTT ngoai Desktop!
pause
