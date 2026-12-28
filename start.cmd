@echo off
setlocal
cd /d "%~dp0"
if /i "%~1"=="--check" (
  call install.cmd
  exit /b
)
if /i "%~1"=="--no-browser" (
  python -B -X utf8 app.py --port 0
  exit /b
)
python -B -X utf8 app.py --port 0 --open
