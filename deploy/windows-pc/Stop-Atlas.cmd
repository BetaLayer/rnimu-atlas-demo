@echo off
setlocal
if not exist "%~dp0runtime\python\python.exe" (
  echo The runtime has not been installed in this folder.
  pause
  exit /b 1
)
"%~dp0runtime\python\python.exe" -X utf8 "%~dp0manage_pc.py" stop
if errorlevel 1 (
  echo.
  pause
  exit /b 1
)
