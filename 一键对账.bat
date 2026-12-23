@echo off
chcp 65001 >nul
title Jeepay - Reconcile
set /p D=Bill date YYYY-MM-DD (Enter = yesterday): 
if "%D%"=="" (
    python "%~dp0scripts\对账.py"
) else (
    python "%~dp0scripts\对账.py" --date %D%
)
echo.
pause
