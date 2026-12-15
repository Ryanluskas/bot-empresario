@echo off
title Bot Empresario
cd /d "%~dp0"
echo Iniciando Bot Empresario...
if exist "venv_win\Scripts\python.exe" (
    venv_win\Scripts\python.exe gui.py
) else (
    python gui.py
)
pause
