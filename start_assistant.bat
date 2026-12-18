@echo off
rem Double-click to start the assistant (always uses the right folder and Python).
cd /d "%~dp0"
".venv\Scripts\python.exe" -u assistant.py
pause
