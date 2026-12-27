@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0portable\bootstrap.ps1" -Run -Server
if errorlevel 1 (
  echo.
  echo Startup failed. Read the messages above. You can run Start-Server.bat again.
  pause
)
endlocal
