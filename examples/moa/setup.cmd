@echo off
setlocal
cd /d "%~dp0"
if /I "%~1"=="online" (
    uv run --no-project --python 3.12.10 python -E -s -B -X utf8 prepare.py --online
) else (
    uv run --offline --no-project --python 3.12.10 python -E -s -B -X utf8 prepare.py
)
if errorlevel 1 (
    pause
    exit /b 1
)
endlocal
