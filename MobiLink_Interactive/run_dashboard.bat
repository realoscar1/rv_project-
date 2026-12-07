@echo off
cd /d "%~dp0"
echo =============================================
echo    MobiLink - Interactive Python Dashboard
echo =============================================
echo Open http://127.0.0.1:8000 in your browser.
echo.
py -3 web_dashboard.py --port 8000
if errorlevel 1 (
    echo.
    echo Could not start the dashboard. Ensure Python 3.10+ is installed.
    pause
)
