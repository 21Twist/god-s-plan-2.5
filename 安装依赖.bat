@echo off
rem FileTool Web - dependency installer (keep ASCII only, works under any codepage)
title FileTool Web - Install Dependencies
cd /d "%~dp0"

echo ============================================================
echo   FileTool Web - new computer dependency installer
echo   Requires: Python 3.13 64-bit, added to PATH.
echo   Internet connection needed (offline: see deploy doc).
echo ============================================================
echo.
where python >nul 2>nul
if errorlevel 1 (
  echo [ERROR] python not found in PATH.
  echo   Install Python 3.13 from https://www.python.org/downloads/
  echo   During setup tick "Add python.exe to PATH".
  pause
  exit /b
)
python -V

echo.
echo Does this computer have an NVIDIA graphics card (GPU)?
echo   [G] Yes - NVIDIA GPU  (fast OCR, needs NVIDIA driver)
echo   [C] No  - CPU only      (integrated graphics / no NVIDIA)
set /p CHOICE=Choose G or C: 
if /i "%CHOICE%"=="G" goto gpu
if /i "%CHOICE%"=="C" goto cpu
echo Invalid choice, defaulting to CPU.
goto cpu

:gpu
echo.
echo [GPU] Installing PyTorch CUDA 12.4 build (torch 2.6.0+cu124)...
python -m pip install torch==2.6.0+cu124 torchvision==0.21.0+cu124 --index-url https://download.pytorch.org/whl/cu124
if errorlevel 1 goto fail
python -m pip install onnxruntime-gpu==1.24.1
if errorlevel 1 goto fail
goto common

:cpu
echo.
echo [CPU] Installing CPU-only PyTorch (PyPI default)...
python -m pip install torch torchvision
if errorlevel 1 goto fail
goto common

:common
echo.
echo Installing base requirements (Flask/opencv/ultralytics/rapidocr...)...
python -m pip install -r requirements.txt
if errorlevel 1 goto fail
echo.
echo ============================================================
echo   Done. Next steps:
echo   1. Put this folder at a pure-English path (e.g. C:\FileToolWeb)
echo   2. Double-click the STARTUP bat in this folder (starts the web app)
echo   3. In the page: engine = RapidOCR, device = GPU or CPU
echo ============================================================
pause
exit /b

:fail
echo.
echo [ERROR] pip install failed. Check your network / index mirror.
pause
exit /b 1