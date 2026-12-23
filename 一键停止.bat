@echo off
chcp 65001 >nul
title Jeepay - Stop
set /p A=Stop Redis / MQ too? (y/N): 
if /i "%A%"=="y" (
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\stop-all.ps1" -All
) else (
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\stop-all.ps1"
)
echo.
pause
