@echo off
rem Runs the Windows window against the fixture page and backend.
rem Usage: run-fixture.bat C:\Path\To\python.exe [--page-origin=file]
rem Run it from this folder after copying Proxymity.exe into the same folder.
if "%~1"=="" (echo Give the full path of python.exe as the first argument.& exit /b 2)
if not exist "%~dp0Proxymity.exe" (echo Copy Proxymity.exe into this folder first.& exit /b 2)
"%~dp0Proxymity.exe" %2 "%~1" "%~dp0backend_fixture.py" "%~dp0Proxymity-page.html" "%~dp0data"
echo Proxymity exited with code %ERRORLEVEL%
