@echo off
chcp 65001 >nul
title Jeepay - Pay and Refund
netstat -ano | findstr ":9219" | findstr "LISTENING" >nul
if errorlevel 1 (
    echo Starting cashier helper ...
    start "cashier-helper" /min cmd /c python "%~dp0scripts\收银台助手.py"
    timeout /t 2 >nul
) else (
    echo Cashier helper already running.
)
start "" "%~dp0一键支付.html"
echo.
echo Payment page opened. Do not close the minimized "cashier-helper" window.
timeout /t 4 >nul
