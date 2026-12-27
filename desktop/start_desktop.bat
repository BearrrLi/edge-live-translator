@echo off
title Live Translator Desktop
cd /d "%~dp0"
"..\.venv\Scripts\python.exe" main.py
if not errorlevel 1 exit /b 0
echo.
echo The translator stopped with an error. Press any key to close.
pause
