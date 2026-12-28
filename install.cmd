@echo off
setlocal
cd /d "%~dp0"
python -B -X utf8 -c "import sys;sys.exit(0 if sys.version_info >= (3,12) else 'Python 3.12+ required')"
if errorlevel 1 exit /b 1
python -B -X utf8 -m unittest discover
if errorlevel 1 exit /b 1
echo Checks passed. Run start.cmd to open the console.
