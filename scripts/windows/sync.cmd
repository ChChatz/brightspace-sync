@echo off
REM One-click sync: signs you in only if the session has lapsed, then downloads
REM whatever is new. Extra arguments pass through, e.g.  sync.cmd --course "HIST 101"
setlocal
set "PY=%USERPROFILE%\bsync-env\venv\Scripts\python.exe"
if defined BSYNC_HOME set "PY=%BSYNC_HOME%\venv\Scripts\python.exe"
set "APP=%~dp0..\..\bsync.py"

if not exist "%PY%" (
    echo Python environment missing:
    echo   %PY%
    echo Run setup.cmd first.
    pause
    exit /b 1
)

echo Syncing Brightspace course files...
echo If your session has lapsed, a browser window will open - sign in there
echo and the sync continues by itself in this same window.
echo.

"%PY%" "%APP%" sync --apply --login-if-needed %*
set RC=%ERRORLEVEL%

if %RC% NEQ 0 (
    echo.
    echo Finished with problems ^(exit %RC%^). See the messages above.
)

echo.
pause
exit /b %RC%
