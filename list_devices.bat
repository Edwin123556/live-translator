@echo off
cd /d "%~dp0"
"%LOCALAPPDATA%\TeamsTranslator\venv\Scripts\python.exe" live_translator.py --list-devices
pause
