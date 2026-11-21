@echo off
rem Test Queue launcher: starts the Pueue daemon if needed, sets up the lanes,
rem then shows the live status view. Safe to run any number of times.
rem Extra arguments are passed to the launcher (e.g. --no-watch).
setlocal EnableExtensions

title Test Queue
mode con: cols=120 lines=40

rem Repo root = the folder above this script, as an absolute path.
for %%I in ("%~dp0..") do set "REPO=%%~fI"

rem Find the global Python that has testqueue installed (py launcher first, then PATH).
set "PY="
for /f "usebackq delims=" %%P in (`py -3 -c "import sys, testqueue; print(sys.executable)" 2^>nul`) do set "PY=%%P"
if not defined PY (
    for /f "usebackq delims=" %%P in (`python -c "import sys, testqueue; print(sys.executable)" 2^>nul`) do set "PY=%%P"
)
if not defined PY (
    echo tq: no Python with the testqueue package found via "py -3" or "python" on PATH.
    echo     Install it with: python -m pip install -e "%REPO%"
    pause
    exit /b 1
)

cd /d "%REPO%"
"%PY%" -m testqueue.launcher %*
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
    echo.
    echo Launcher exited with code %RC%.
    pause
)
exit /b %RC%
