@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Run install.cmd first.
  exit /b 1
)
".venv\Scripts\python.exe" -B -X utf8 configure.py --check || exit /b 1
".venv\Scripts\python.exe" -B -X utf8 studio_app.py
exit /b %errorlevel%
