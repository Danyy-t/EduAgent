@echo off
setlocal
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\check_environment.ps1" -ProjectRoot "%~dp0"
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" (
  echo.
  echo Environment check reported missing or incompatible components. Exit code: %RESULT%
  pause
)
exit /b %RESULT%
