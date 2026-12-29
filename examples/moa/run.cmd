@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Run setup.cmd first. See README.md for the models.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -E -s -B -X utf8 launch.py
if errorlevel 1 pause
endlocal
