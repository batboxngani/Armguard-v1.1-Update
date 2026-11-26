@echo off
REM Runs ARMGUARD Local from source (for testing on this PC). Needs the project venv.
cd /d "%~dp0..\project"
"%~dp0..\venv\Scripts\python.exe" -m pip install waitress >nul 2>nul
"%~dp0..\venv\Scripts\python.exe" armguard_local_server.py
pause
