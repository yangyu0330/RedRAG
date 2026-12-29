@echo off
setlocal
cd /d "%~dp0"
".venv\Scripts\python.exe" -E -s -B -X utf8 launch.py --stop
if errorlevel 1 pause
endlocal
