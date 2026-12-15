@echo off
rem Build a single TeamsTranslator.exe (run this on any PC that has Python 3.11+).
rem The .exe can then be copied to a PC without Python.
cd /d "%~dp0"
set "BENV=%LOCALAPPDATA%\TeamsTranslator\build-venv"

where py >nul 2>nul
if %errorlevel%==0 (
    py -3 -m venv "%BENV%"
) else (
    python -m venv "%BENV%"
)
if not exist "%BENV%\Scripts\python.exe" (
    echo [ERROR] Python not found.
    pause
    exit /b 1
)
"%BENV%\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt pyinstaller
if errorlevel 1 (
    echo [ERROR] Package install failed.
    pause
    exit /b 1
)
"%BENV%\Scripts\pyinstaller.exe" --noconfirm --onefile --windowed --name TeamsTranslator ^
    --collect-all faster_whisper --collect-binaries ctranslate2 --collect-data opencc ^
    live_translator.py
if errorlevel 1 (
    echo [ERROR] Build failed.
    pause
    exit /b 1
)
echo.
echo Done: dist\TeamsTranslator.exe
echo Copy it together with config.json to any folder.
pause
