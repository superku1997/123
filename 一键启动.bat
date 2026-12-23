@echo off
chcp 65001 >nul
title Jeepay - Start All
echo ============================================
echo   Jeepay local environment - starting...
echo ============================================
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start-all.ps1"
echo.
pause
