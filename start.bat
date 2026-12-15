@echo off
setlocal
cd /d "%~dp0"
rem Python environment lives on the local disk (fast even if this folder is on a network drive)
set "ENVDIR=%LOCALAPPDATA%\TeamsTranslator\venv"
set "PY=%ENVDIR%\Scripts\python.exe"
set "PYW=%ENVDIR%\Scripts\pythonw.exe"
set "MARK=%ENVDIR%\installed-v3.txt"

if exist "%MARK%" goto check
if exist "%ENVDIR%\installed-v2.txt" if exist "%PY%" goto update

echo ============================================================
echo  First run: installing (3-10 minutes, only once)
echo  Location: %ENVDIR%
echo ============================================================
if exist "%ENVDIR%" rmdir /s /q "%ENVDIR%"
where py >nul 2>nul
if %errorlevel%==0 (
    py -3 -m venv "%ENVDIR%"
) else (
    python -m venv "%ENVDIR%"
)
if not exist "%PY%" goto nopython
"%PY%" -m pip install --upgrade pip --disable-pip-version-check

:update
echo Installing / updating packages...
"%PY%" -m pip install -r requirements.txt --disable-pip-version-check
if errorlevel 1 goto pipfail
echo ok> "%MARK%"
echo.
echo Install finished.

:check
"%PY%" live_translator.py --check
if %errorlevel%==3 goto needkeys
if errorlevel 1 goto checkfail

start "" "%PYW%" live_translator.py
exit /b 0

:needkeys
echo.
echo Please put your API keys into config.json (Notepad will open now),
echo save it, then run start.bat again.
notepad "%~dp0config.json"
exit /b 0

:nopython
echo.
echo [ERROR] Python not found. See README.md, section 1.
pause
exit /b 1

:pipfail
echo.
echo [ERROR] Package install failed (see messages above).
echo         On a company network, see README.md section "Proxy".
pause
exit /b 1

:checkfail
echo.
echo [ERROR] See the message above. To reinstall, delete this folder and run start.bat again:
echo         %ENVDIR%
pause
exit /b 1
