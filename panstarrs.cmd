@echo off
setlocal
set "PYTHONUTF8=1"
set "PANSTARRS_PY=%~dp0.venv\Scripts\python.exe"
if exist "%PANSTARRS_PY%" goto run
set "PANSTARRS_PY=%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
if exist "%PANSTARRS_PY%" goto run
set "PANSTARRS_PY=python"
:run
if "%~1"=="" goto viewer
"%PANSTARRS_PY%" "%~dp0survey.py" %*
exit /b %errorlevel%
:viewer
"%PANSTARRS_PY%" "%~dp0survey.py" serve --open
if errorlevel 1 pause
