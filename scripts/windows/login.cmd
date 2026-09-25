@echo off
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

echo ============================================================
echo  A browser window will open. Sign in to Brightspace.
echo.
echo  If you are asked "Stay signed in?", click YES.
echo  Some schools hide that prompt - if you never see it, that
echo  is normal and nothing is wrong.
echo.
echo  Leave the window OPEN until this reports success. It will
echo  then tell you whether a lasting sign-in was granted.
echo ============================================================
echo.

"%PY%" "%APP%" login
set RC=%ERRORLEVEL%

echo.
pause
exit /b %RC%
