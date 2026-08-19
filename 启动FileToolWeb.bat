@echo off
rem FileTool Web launcher (ASCII-only, works under any codepage)
title FileTool Web
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
  echo [ERROR] python not found in PATH. Please install Python 3 first.
  pause
  exit /b
)
echo Starting FileTool Web...
echo Browser will open automatically at http://127.0.0.1:5001
echo First start loads the YOLO model, please wait 10-20 seconds...
python app.py
pause
