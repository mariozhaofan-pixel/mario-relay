@echo off
setlocal
cd /d "%~dp0"
python -B -X utf8 update.py
if errorlevel 1 exit /b 1
call install.cmd
