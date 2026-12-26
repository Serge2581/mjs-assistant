@echo off
cd /d "%~dp0"
if not exist "%~dp0python\pythonw.exe" (
  echo Python runtime not found in this folder.
  pause
  exit /b 1
)
rem 用 pythonw 无控制台方式启动服务：不再弹出黑色控制台窗口，也避免误关窗口把服务一起杀掉
start "" "%~dp0python\pythonw.exe" -u "%~dp0studio\main.py"
exit
