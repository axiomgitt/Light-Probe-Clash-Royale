@echo off
cd /d "%~dp0"
echo Creating Python virtual environment (.venv)...
python -m venv .venv
if errorlevel 1 (
    echo Error: Python not found in PATH. Install Python 3.12+ and re-run install.bat.
    pause
    exit /b 1
)
echo Installing dependencies...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
echo Installation complete. You can now launch LightAI.exe
pause
