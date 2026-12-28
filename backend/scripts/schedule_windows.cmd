@echo off
rem KOC Monthly Review: create (or replace) the Windows scheduled task.
rem It runs on the 3rd of every month at 09:00 (PC clock on India Standard Time) and reports on the
rem previous month (the last complete month), so the month's data has two days to settle.
rem Run this from Command Prompt as the Windows user who ran "python -m koc_review login".
rem Usage: schedule_windows.cmd [--no-email]   (--no-email: the report website is the delivery)
setlocal
set "ARGS="
if /I "%~1"=="--no-email" set "ARGS= --no-email"
set "BACKEND=%~dp0.."
for %%I in ("%BACKEND%") do set "BACKEND=%%~fI"
set "PY=%BACKEND%\.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo Python not found at %PY%. Set up the venv first: see docs\DEPLOY.md.
  exit /b 1
)
schtasks /Create /F /TN "KOC Monthly Review" /SC MONTHLY /D 3 /ST 09:00 /TR "\"%PY%\" -m koc_review run%ARGS%"
if errorlevel 1 exit /b 1
echo.
echo Scheduled: the 3rd of every month at 09:00, reporting on the previous month.
echo In Task Scheduler (taskschd.msc) tick Settings ^> "Run task as soon as possible after a scheduled start is missed".
echo To remove it: schtasks /Delete /TN "KOC Monthly Review" /F
