@echo off
rem Proxymity uninstaller for Windows: finds Python 3.11 or newer, then runs uninstall.py (all the logic is there).
setlocal
cd /d "%~dp0"
set "PYCMD="
call :try py -3.12
call :try py -3.11
call :try py -3
call :try python
if not defined PYCMD (
  echo Proxymity: Python 3.11 or newer was not found.
  echo Proxymity: Install it from https://www.python.org/downloads/windows/ and tick "Add python.exe to PATH".
  echo Proxymity: The Microsoft Store "python" shortcut does not count. Then run this file again.
  set "RC=12"
  goto :finish
)
%PYCMD% "%~dp0uninstall.py" %*
set "RC=%ERRORLEVEL%"
:finish
if not defined PROXYMITY_NO_PAUSE pause
exit /b %RC%

:try
if defined PYCMD exit /b 0
%* -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
if not errorlevel 1 set "PYCMD=%*"
exit /b 0
