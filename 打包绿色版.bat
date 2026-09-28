@echo off
REM ============================================================
REM  Build the portable ("green") package:
REM  bundles THIS PC's Python runtime next to the app, then zips it.
REM  Result: dist\SteamAchieveTool-green.zip  (no Python needed by the user)
REM
REM  ASCII only on purpose: cmd mis-parses non-ASCII .bat files,
REM  which makes the window flash and close with no output.
REM ============================================================
setlocal EnableExtensions
cd /d "%~dp0"
set "LOG=%~dp0build_green_log.txt"
echo ==== green package build %DATE% %TIME% ==== > "%LOG%"

call :build >> "%LOG%" 2>&1
set "RC=%ERRORLEVEL%"

echo ---------- build_green_log.txt ----------
type "%LOG%"
echo ----------------------------------------
echo.
if "%RC%"=="0" (
    echo DONE. Look in the "dist" folder for the zip.
) else (
    echo FAILED with exit code %RC%.
    echo Send build_green_log.txt to the developer.
)
echo.
pause
endlocal
exit /b %RC%


:build
echo [1/3] looking for a 64-bit Python ...
set "PY="
where python >nul 2>nul && set "PY=python"
if not defined PY ( where py >nul 2>nul && set "PY=py" )
if not defined PY (
    echo [ERROR] Python not found in PATH.
    echo         Install 64-bit Python 3.8+ from https://www.python.org/downloads/
    exit /b 1
)
%PY% -c "import struct,sys;print('python bits:',struct.calcsize('P')*8);sys.exit(0 if struct.calcsize('P')*8==64 else 1)"
if errorlevel 1 (
    echo [ERROR] 32-bit Python detected, a 64-bit one is required.
    exit /b 1
)

echo [2/3] building the green package ...
%PY% "tools\build_green.py"
if errorlevel 1 (
    echo [ERROR] build failed, see the messages above.
    exit /b 1
)

if not exist "dist\SteamAchieveTool-green.zip" (
    echo [ERROR] python reported success, but dist\SteamAchieveTool-green.zip is missing.
    echo [ERROR] If build_green.py was killed, check the messages above.
    exit /b 1
)
echo [3/3] done
exit /b 0
