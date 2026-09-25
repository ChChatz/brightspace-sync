@echo off
REM One-time setup: builds the Python environment for the Brightspace sync in
REM %USERPROFILE%\bsync-env (or %BSYNC_HOME% if set) - outside any synced folder.
setlocal

set "HOME_DIR=%USERPROFILE%\bsync-env"
if defined BSYNC_HOME set "HOME_DIR=%BSYNC_HOME%"
set "PY=%HOME_DIR%\venv\Scripts\python.exe"
set "REQ=%~dp0..\..\requirements.txt"

echo Creating environment in %HOME_DIR%
echo.

where python >nul 2>&1
if errorlevel 1 (
    echo ERROR: 'python' is not on your PATH.
    echo Install Python 3.10+ from python.org ^(tick "Add python.exe to PATH"^),
    echo or edit this file to use a full path such as C:\Python314\python.exe
    pause
    exit /b 1
)

if not exist "%PY%" (
    python -m venv "%HOME_DIR%\venv"
    if errorlevel 1 goto :failed
) else (
    echo venv already exists, reusing it.
)

echo.
echo Installing requirements...
"%PY%" -m pip install --upgrade pip
"%PY%" -m pip install -r "%REQ%"
if errorlevel 1 goto :failed

echo.
echo Installing the Chromium browser ^(~150 MB, this takes a minute^)...
"%PY%" -m playwright install chromium
if errorlevel 1 goto :failed

echo.
echo ============================================
echo Setup complete.
echo   Environment: %HOME_DIR%
echo.
echo Next: copy config.example.json to config.json, set your host,
echo then run login.cmd and sign in to Brightspace.
echo ============================================
echo.
pause
exit /b 0

:failed
echo.
echo Setup FAILED. Fix the error above and re-run.
pause
exit /b 1
