@echo off
chcp 65001 >nul
setlocal
title Protean - Data Translator Web Console

cd /d "%~dp0"
set "PYTHONUTF8=1"

set "PYTHON_EXE="
if exist ".state\venv\Scripts\python.exe" (
    set "PYTHON_EXE=.state\venv\Scripts\python.exe"
) else if exist ".venv\Scripts\python.exe" (
    set "PYTHON_EXE=.venv\Scripts\python.exe"
) else (
    where python >nul 2>nul
    if not errorlevel 1 set "PYTHON_EXE=python"
)

if "%PYTHON_EXE%"=="" (
    echo [ERROR] Python environment not found.
    echo Please create .state\venv or install Python 3.11+ into PATH first.
    pause
    exit /b 1
)

echo ========================================================
echo   Protean - Data Translator Local Web Console
echo   Python: %PYTHON_EXE%
echo   Press Ctrl+C to stop the server.
echo ========================================================
echo.

"%PYTHON_EXE%" -m data_translator ui %*
set "EXIT_CODE=%ERRORLEVEL%"

if not "%EXIT_CODE%"=="0" (
    echo.
    echo [ERROR] Service exited with code %EXIT_CODE%.
    pause
)
exit /b %EXIT_CODE%
