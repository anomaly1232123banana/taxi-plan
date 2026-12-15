@echo off
cd /d "%~dp0"
rem Task Scheduler's PATH has no Python
set "PATH=%LOCALAPPDATA%\Programs\Python\Python313;%PATH%"
if not exist logs mkdir logs
rem the task fires hourly after 10:00 so a PC that was off still catches up; do nothing once today's plan exists
python is_fresh.py && exit /b 0
python scan.py >> "logs\scheduler.log" 2>&1
if errorlevel 1 (
  rem retry once after 10 minutes (ping is a delay that works without a console)
  ping -n 601 127.0.0.1 >nul
  python scan.py >> "logs\scheduler.log" 2>&1
)
exit /b %errorlevel%
