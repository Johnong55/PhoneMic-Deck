@echo off
setlocal
title Phone Live Mic (ADB + scrcpy)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0phone-mic.ps1" %*
if errorlevel 1 (
    echo.
    echo [Loi] Chuong trinh dung voi ma loi %ERRORLEVEL%.
    pause
)
