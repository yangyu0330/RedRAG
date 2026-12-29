@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Run setup.cmd first. See README.md for the models.
    pause
    exit /b 1
)
if not exist ".cache\models.key" (
    echo Start the chatbot with run.cmd first.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -E -s -B -X utf8 -u rehearse.py --show --capture
if errorlevel 1 pause
endlocal
