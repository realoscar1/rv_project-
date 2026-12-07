@echo off
setlocal
cd /d "%~dp0"
title MobiLink - OEIRAS PILOT + SIMULADOR VISUAL
where py >nul 2>&1
if errorlevel 1 (
  echo Python nao encontrado. Vou abrir a demonstracao visual em HTML.
  start "" "%~dp0index.html"
  echo Para ligar ao backend Python, instala Python 3.10 ou superior.
  pause
  exit /b 0
)
echo =============================================
echo    MobiLink - OEIRAS PILOT + SIMULADOR VISUAL
 echo =============================================
echo A selecionar uma porta livre para nao abrir a versao antiga...
echo O navegador vai abrir automaticamente.
echo Para terminar, fecha esta janela ou prime Ctrl+C.
echo.
py -3 web_dashboard.py --port 0 --open-browser
if errorlevel 1 (
 echo O servidor nao iniciou. Abre index.html para a demonstracao visual.
 pause
)
endlocal
