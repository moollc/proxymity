@echo off
rem Windows PowerShell is available on supported Windows 10 and 11 PCs.
setlocal
cd /d "%~dp0"
if /I "%~1"=="--check" (
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0bootstrap.ps1" -Check
) else (
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0bootstrap.ps1" %*
)
set "RC=%ERRORLEVEL%"
if not defined PROXYMITY_NO_PAUSE pause
exit /b %RC%
