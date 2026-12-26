@echo off
setlocal
cd /d "%~dp0"
set "PY=D:\Programme\UltraStarPlay-v1.7.1-beta1-Windows64\.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo Die bestehende Python-Umgebung wurde nicht gefunden.
  echo Bitte den PY-Pfad in dieser Datei anpassen.
  pause
  exit /b 1
)
"%PY%" -B main.py
if errorlevel 1 pause
