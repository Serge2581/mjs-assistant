@echo off
cd /d "%~dp0"

rem Night mode: start studio, then start the night orchestrator.
rem   - 01:00 run the daily routine
rem   - when daily finishes, start the endless Qianli task
rem   - keep watching every 30s, restart on stall, stop at 10:00
rem Both processes are started from Explorer (no agent session), so they
rem survive after any chat window is closed.

if not exist "%~dp0python\pythonw.exe" (
  echo Python runtime not found in this folder.
  pause
  exit /b 1
)

start "" "%~dp0python\pythonw.exe" "%~dp0studio\main.py"
timeout /t 3 /nobreak >nul
start "" "%~dp0python\pythonw.exe" "%~dp0tools\night_run.py" --at 01:00 --until 10:00
exit
