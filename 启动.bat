@echo off
REM Steam Achievement Tool - launcher (keeps the console open for diagnostics)
setlocal
cd /d "%~dp0"

set "PY="
if exist "python\python.exe" set "PY=python\python.exe"
if not defined PY ( where python >nul 2>nul && set "PY=python" )
if not defined PY ( where py >nul 2>nul && set "PY=py" )
if not defined PY (
    echo [ERROR] Python not found.
    echo         Install 64-bit Python 3.8+ from https://www.python.org/downloads/
    echo         and tick "Add python.exe to PATH", or use the green package.
    pause
    exit /b 1
)

"%PY%" main.py %*
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
    echo.
    echo [ERROR] exited with code %RC%
    pause
)
endlocal