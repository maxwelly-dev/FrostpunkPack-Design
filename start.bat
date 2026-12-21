@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" python -m venv .venv
if errorlevel 1 exit /b 1
".venv\Scripts\python.exe" -m pip install -r requirements-oversee.txt
if errorlevel 1 exit /b 1
".venv\Scripts\python.exe" -m tools.oversee.web_server --db run.sqlite
