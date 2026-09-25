@echo off
REM One-time: puts a "Brightspace Sync" shortcut on your Desktop.
setlocal

echo Creating Desktop shortcut...
echo.

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0make-shortcut.ps1"
set RC=%ERRORLEVEL%

if %RC% NEQ 0 (
    echo.
    echo Shortcut creation failed ^(exit %RC%^).
)

echo.
pause
exit /b %RC%
