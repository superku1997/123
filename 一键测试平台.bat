@echo off
chcp 65001 >nul
title Jeepay Test Platform
cd /d "%~dp0test-platform"
echo ============================================
echo   Jeepay Test Platform  ^|  http://127.0.0.1:9300
echo ============================================
start "" cmd /c "timeout /t 2 >nul & start http://127.0.0.1:9300"
python app.py
echo.
echo Platform stopped.
pause
