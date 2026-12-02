@echo off
setlocal
cd /d "%~dp0"

where python >nul 2>&1
if errorlevel 1 (
    echo [LocalFlix] Python 3.11+ was not found on PATH.
    echo Please install Python from https://www.python.org/downloads/ and check "Add Python to PATH".
    pause
    exit /b 1
)

python run.py %*
if errorlevel 1 (
    echo.
    echo [LocalFlix] Exited with an error. Check the messages above.
    pause
)
endlocal
