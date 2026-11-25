@echo off
rem Double-click this file on Windows, or run it from any terminal.
rem It starts the server, opens the Cloudflare tunnel, prints the URL and
rem password, and tests the terminal for you.
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo.
  echo   Python was not found on PATH.
  echo   Install it from https://python.org and tick "Add python.exe to PATH".
  echo.
  pause
  exit /b 1
)

python -m folderhost up %*

echo.
echo   folderhost has stopped.
pause
