@echo off
setlocal
cd /d "%~dp0"
where git >nul 2>nul
if errorlevel 1 (
  echo Git not found. Install Git and add it to PATH.
  pause
  exit /b 1
)
where py >nul 2>nul
if errorlevel 1 (
  where python >nul 2>nul
  if errorlevel 1 (
    echo Python 3.12+ not found.
    pause
    exit /b 1
  )
  python -m darckhub serve
) else (
  py -3 -m darckhub serve
)
if errorlevel 1 pause
