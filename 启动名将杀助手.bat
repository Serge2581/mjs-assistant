@echo off
cd /d "%~dp0"
if not exist "%~dp0python\pythonw.exe" (
  echo Python runtime not found in this folder.
  pause
  exit /b 1
)
start "" "%~dp0python\pythonw.exe" "%~dp0studio\main.py"
exit
