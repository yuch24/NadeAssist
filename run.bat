@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    py -3.12 -m venv .venv || goto fail
)
".venv\Scripts\python.exe" -c "import PySide6.QtMultimedia, yt_dlp, reportlab" 2>nul
if errorlevel 1 (
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto fail
)
".venv\Scripts\python.exe" -m app %* || goto fail
exit /b 0
:fail
echo Check Python 3.12 and dependencies. See README.md.
pause
exit /b 1
