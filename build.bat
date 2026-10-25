@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" py -3 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt pyinstaller
if errorlevel 1 goto :error
.venv\Scripts\python.exe build.py
if errorlevel 1 goto :error
echo Done: see the dist folder
exit /b 0
:error
echo Build failed.
pause
exit /b 1
