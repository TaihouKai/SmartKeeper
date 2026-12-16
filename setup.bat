@echo off
rem SmartKeeper: install the first time, update every time after. Just double-click.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0deploy\install.ps1" %*
echo.
pause
