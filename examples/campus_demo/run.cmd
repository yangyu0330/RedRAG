@echo off
setlocal
set "opts="
if /i "%~1"=="--no-open" set "opts=--no-open"
pushd "%~dp0..\.." || exit /b 1
if exist ".cache\talk-env\Scripts\python.exe" (
  ".cache\talk-env\Scripts\python.exe" -E -s -B -X utf8 "examples\campus_demo\launch.py" %opts%
) else (
  py -3.12 -E -s -B -X utf8 "examples\campus_demo\launch.py" %opts%
)
set "result=%errorlevel%"
if not "%result%"=="0" if not defined opts pause
popd
endlocal & exit /b %result%
