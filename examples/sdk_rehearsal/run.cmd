@echo off
setlocal
pushd "%~dp0..\.."
if not exist ".venv\Scripts\pythonw.exe" (
    echo RedRAG needs the project environment. Follow examples\sdk_rehearsal\README.md first.
    pause
    popd
    exit /b 1
)
start "RedRAG SDK" ".venv\Scripts\pythonw.exe" -B -X utf8 "examples\sdk_rehearsal\desktop.py"
popd
endlocal
