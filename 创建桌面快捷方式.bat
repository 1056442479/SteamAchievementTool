@echo off
REM Create a desktop shortcut with the app icon.
REM ASCII only + CRLF endings on purpose: cmd mis-parses non-ASCII / LF-only .bat files.
setlocal
cd /d "%~dp0"

if not exist "assets\icon.ico" (
    echo [INFO] assets\icon.ico not found - generating it first...
    where python >nul 2>nul && python tools\make_icon.py
)

set "LAUNCHER="
for %%F in ("%~dp0*.vbs") do if not defined LAUNCHER set "LAUNCHER=%%~fF"
if not defined LAUNCHER (
    echo [ERROR] no .vbs launcher found next to this script.
    pause
    exit /b 1
)

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$root = '%~dp0'.TrimEnd('\');" ^
  "$desktop = [Environment]::GetFolderPath('Desktop');" ^
  "$lnkPath = Join-Path $desktop 'Steam Achievement Tool.lnk';" ^
  "$ws = New-Object -ComObject WScript.Shell;" ^
  "$lnk = $ws.CreateShortcut($lnkPath);" ^
  "$lnk.TargetPath = Join-Path $env:SystemRoot 'System32\wscript.exe';" ^
  "$lnk.Arguments = '\"' + '%LAUNCHER%' + '\"';" ^
  "$lnk.WorkingDirectory = $root;" ^
  "$ico = Join-Path $root 'assets\icon.ico';" ^
  "if (Test-Path $ico) { $lnk.IconLocation = $ico };" ^
  "$lnk.Save();" ^
  "Write-Host 'Shortcut created:' $lnkPath"

echo.
pause
endlocal