@echo off
setlocal
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start_eduagent.ps1" -ProjectRoot "%~dp0"
set "RESULT=%ERRORLEVEL%"
if not "%RESULT%"=="0" (
  echo.
  echo EduAgent stopped with exit code %RESULT%.
  pause
)
exit /b %RESULT%
