@echo off
setlocal
cd /d "%~dp0"
set "SAE_APP_PYTHON=%~dp0runtime\python.exe"
if not exist "%SAE_APP_PYTHON%" set "SAE_APP_PYTHON=%~dp0runtime-assets\windows-x64\python.exe"
if not exist "%SAE_APP_PYTHON%" (
    echo Python runtime missing. Fully extract the application ZIP.
    echo Source checkout: run py -3.12 tools\runtime.py to prepare it.
    if not defined SAE_NONINTERACTIVE pause
    exit /b 1
)
"%SAE_APP_PYTHON%" -X utf8 -B "%~dp0tools\start-app.py" %*
if errorlevel 1 (
    echo.
    echo Startup failed. See the message above.
    if not defined SAE_NONINTERACTIVE pause
    exit /b 1
)
