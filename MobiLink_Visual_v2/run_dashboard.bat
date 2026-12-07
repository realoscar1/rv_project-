@echo off
cd /d "%~dp0"
echo MobiLink VISUAL v2 - selecting an available port.
py -3 web_dashboard.py --port 0 --open-browser
if errorlevel 1 pause
