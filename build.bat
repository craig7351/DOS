@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" py -3 -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt pyinstaller
.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean --onefile --windowed --name "按鍵精靈" --exclude-module mss --exclude-module PIL app.py
if errorlevel 1 pause & exit /b 1
echo Done: dist\按鍵精靈.exe
pause
