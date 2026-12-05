@echo off
setlocal
cd /d "%~dp0"

set "PY_CMD="
py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if errorlevel 0 if not errorlevel 1 (
    set "PY_CMD=py -3"
    goto :run_app
)

python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if errorlevel 0 if not errorlevel 1 (
    set "PY_CMD=python"
    goto :run_app
)

python3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if errorlevel 0 if not errorlevel 1 (
    set "PY_CMD=python3"
    goto :run_app
)

echo ========================================================
echo   Python 3.10 or newer was not found.
echo ========================================================
echo.
echo Please install Python 3 from:
echo   https://www.python.org/downloads/
echo.
echo During setup, check "Add python.exe to PATH", then
echo double-click "Start Subject Allocator.bat" again.
echo.
pause
exit /b 1

:run_app
echo Starting Subject Allocator with %PY_CMD%...
%PY_CMD% "%~dp0app.py" --port 8765
if errorlevel 1 (
    echo.
    echo Subject Allocator exited with an error.
    pause
    exit /b 1
)
endlocal
exit /b 0
