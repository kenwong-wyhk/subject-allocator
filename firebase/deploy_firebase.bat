@echo off
setlocal
set "FIREBASE_DIR=%~dp0"
cd /d "%FIREBASE_DIR%"

echo ========================================================
echo   Subject Allocator - Deploy Firebase Student Portal
echo   Option A (Zero Exam Marks Online)
echo ========================================================
echo.

call npx --version >nul 2>nul
if errorlevel 1 (
    echo Error: Node.js / npx was not found.
    echo Install Node.js LTS from https://nodejs.org/ and run this script again.
    echo.
    pause
    exit /b 1
)

if exist "%FIREBASE_DIR%public\firebase-config.js" goto :check_firebaserc
if exist "%FIREBASE_DIR%..\.portal_config.json" goto :generate_config

echo Error: Missing firebase\public\firebase-config.js (and no .portal_config.json found).
echo Follow FIREBASE_SETUP.md or save your firebaseConfig in Subject Allocator
echo (Student portal -^> Firebase configuration) first, then run this script again.
echo.
pause
exit /b 1

:generate_config
echo Generating firebase\public\firebase-config.js from local .portal_config.json...
set "PY_CMD="
py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if errorlevel 0 if not errorlevel 1 (
    set "PY_CMD=py -3"
    goto :run_sync_config
)
python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if errorlevel 0 if not errorlevel 1 (
    set "PY_CMD=python"
    goto :run_sync_config
)
python3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>nul
if errorlevel 0 if not errorlevel 1 (
    set "PY_CMD=python3"
    goto :run_sync_config
)

echo Error: Python 3.10 or newer is required to read .portal_config.json.
echo Install Python 3 from https://www.python.org/downloads/
echo and check "Add python.exe to PATH", then run this script again.
echo.
pause
exit /b 1

:run_sync_config
%PY_CMD% "%FIREBASE_DIR%sync_hosting_config.py" "%FIREBASE_DIR%..\.portal_config.json" "%FIREBASE_DIR%."
if errorlevel 1 (
    echo.
    echo Error: Failed to generate Firebase hosting config from .portal_config.json.
    pause
    exit /b 1
)

:check_firebaserc
set "PROJECT_ID="
if exist "%FIREBASE_DIR%.firebaserc" (
    echo Using project from firebase\.firebaserc.
    goto :deploy
)
set /p PROJECT_ID="Enter your Firebase Project ID (e.g. wyhk-electives-2026): "

:deploy
echo.
echo Step 1: Sign in to Firebase CLI if needed...
call npx --yes firebase-tools login
if errorlevel 1 (
    echo.
    echo Error: Firebase CLI login failed.
    pause
    exit /b 1
)

echo.
echo Step 2: Deploying Firestore Rules, Indexes, and Hosting...
if defined PROJECT_ID (
    call npx --yes firebase-tools deploy --only firestore:rules,firestore:indexes,hosting --project "%PROJECT_ID%"
) else (
    call npx --yes firebase-tools deploy --only firestore:rules,firestore:indexes,hosting
)
if errorlevel 1 (
    echo.
    echo Error: Firebase deployment failed.
    pause
    exit /b 1
)

echo.
echo Deployment complete!
pause
endlocal
exit /b 0
