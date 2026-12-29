@echo off
rem KOC Monthly Review: create (or replace) the Windows scheduled tasks.
rem "KOC Monthly Review" runs schedule-tick every day at 09:00 (PC clock on India Standard Time): from
rem the 3rd to the 10th it syncs the previous month (a draft, never published) unless that month is
rem already approved, and emails the admin. Other days it does nothing.
rem With --with-admin it also creates "KOC Monthly Review admin": the admin web app (serve on
rem 127.0.0.1:8085) started when the PC starts, for cloudflared to reach (docs\DEPLOY.md, Option B).
rem Run this from Command Prompt as the Windows user who ran "python -m koc_review login".
rem Usage: schedule_windows.cmd [--with-admin]
setlocal
set "BACKEND=%~dp0.."
for %%I in ("%BACKEND%") do set "BACKEND=%%~fI"
set "PY=%BACKEND%\.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo Python not found at %PY%. Set up the venv first: see docs\DEPLOY.md.
  exit /b 1
)
schtasks /Create /F /TN "KOC Monthly Review" /SC DAILY /ST 09:00 /TR "\"%PY%\" -m koc_review schedule-tick"
if errorlevel 1 exit /b 1
echo.
echo Scheduled: every day at 09:00 (syncs the previous month from the 3rd to the 10th).
if /I "%~1"=="--with-admin" (
  schtasks /Create /F /TN "KOC Monthly Review admin" /SC ONSTART /DELAY 0001:00 /RU "%USERNAME%" /TR "\"%PY%\" -m koc_review serve --host 127.0.0.1 --port 8085"
  if errorlevel 1 exit /b 1
  echo Scheduled: the admin app at start-up, on http://127.0.0.1:8085/
)
echo In Task Scheduler (taskschd.msc) tick Settings ^> "Run task as soon as possible after a scheduled start is missed".
echo To remove: schtasks /Delete /TN "KOC Monthly Review" /F   (and "KOC Monthly Review admin")
