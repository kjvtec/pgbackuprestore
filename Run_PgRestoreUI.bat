@echo off
cd /d "%~dp0"
start "" pythonw "%~dp0PgRestoreUI.py"
if errorlevel 1 python "%~dp0PgRestoreUI.py"
