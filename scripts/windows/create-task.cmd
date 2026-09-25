@echo off
REM One-time: schedules "Brightspace Sync" to run every day.
REM Default time is 09:45. Pass another as HH:MM, e.g.  create-task.cmd 07:30
setlocal

set "AT=%~1"
if "%AT%"=="" set "AT=09:45"

echo Registering the daily %AT% scheduled task...
echo.

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0make-task.ps1" -At "%AT%"
set RC=%ERRORLEVEL%

if %RC% NEQ 0 (
    echo.
    echo Task registration failed ^(exit %RC%^).
    echo If it mentions access denied, right-click this file and
    echo choose "Run as administrator".
)

echo.
pause
exit /b %RC%
