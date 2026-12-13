@echo off
setlocal
cd /d "%~dp0"
set "ARK_HARNESS_CONFIG=%~dp0config.yaml"
set "PYTHONPATH=%~dp0"
"%~dp0.venv\Scripts\python.exe" -X utf8 -B -m harness.live --new
set "status=%errorlevel%"
if not "%status%"=="0" pause
exit /b %status%