@echo off
setlocal
call "%~dp0firebase\deploy_firebase.bat"
exit /b %ERRORLEVEL%
