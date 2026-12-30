@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  where py >nul 2>nul
  if errorlevel 1 (
    python -m venv .venv
  ) else (
    py -3.12 -m venv .venv
  )
  if errorlevel 1 goto failed
)
set "PY=.venv\Scripts\python.exe"
"%PY%" -B -X utf8 -c "import sys; sys.exit(0 if sys.version_info >= (3,12) and sys.maxsize > 2**32 else 'Use 64-bit Python 3.12 or newer')" || goto failed
"%PY%" -m pip install --disable-pip-version-check --only-binary=:all: -r requirements.txt || goto failed
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "..\build-windows.ps1" || goto failed
"%PY%" -B -X utf8 configure.py --init-only || goto failed
"%PY%" -B -X utf8 configure.py --check || goto failed
echo Ready. Edit local\profile.json and run configure.cmd, then start.cmd.
exit /b 0

:failed
echo Studio setup did not finish. See the error above.
exit /b 1
