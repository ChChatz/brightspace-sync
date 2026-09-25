@echo off
REM Scheduled-task entry point. Same sync as sync.cmd but never waits for a keypress
REM (a `pause` here would leave a window open forever) and keeps a log of each run.
setlocal

set "PY=%USERPROFILE%\bsync-env\venv\Scripts\python.exe"
if defined BSYNC_HOME set "PY=%BSYNC_HOME%\venv\Scripts\python.exe"
set "APP=%~dp0..\..\bsync.py"
set "STATE=%~dp0..\..\state"
set "LOG=%STATE%\last-run.log"

if not exist "%STATE%" mkdir "%STATE%"

if not exist "%PY%" (
    echo [%DATE% %TIME%] Python environment missing: %PY% > "%LOG%"
    echo Run setup.cmd. >> "%LOG%"
    exit /b 1
)

echo [%DATE% %TIME%] Starting scheduled sync > "%LOG%"
"%PY%" "%APP%" sync --apply --login-if-needed >> "%LOG%" 2>&1
set RC=%ERRORLEVEL%
echo [%DATE% %TIME%] Finished with exit code %RC% >> "%LOG%"

exit /b %RC%
