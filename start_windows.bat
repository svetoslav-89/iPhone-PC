@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

call :findpy
if defined PY goto :havepy

echo Python not found - installing it automatically (1-2 minutes)...
where winget >nul 2>nul || goto :nowinget
winget install -e --id Python.Python.3.12 --scope user --silent --accept-package-agreements --accept-source-agreements
set "PATH=%LOCALAPPDATA%\Programs\Python\Python312;%LOCALAPPDATA%\Programs\Python\Python312\Scripts;%LOCALAPPDATA%\Programs\Python\Launcher;%PATH%"
call :findpy
if defined PY goto :havepy
goto :nopy

:havepy
if exist .venv if not exist .venv\Scripts\python.exe rmdir /s /q .venv
if exist .venv\Scripts\python.exe goto :deps
echo First-time setup...
%PY% -m venv .venv
if errorlevel 1 goto :fail

:deps
.venv\Scripts\python.exe -m pip install -q --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto :fail
.venv\Scripts\python.exe photo_receiver.py %*
pause
exit /b 0

:findpy
set "PY="
py -3 --version >nul 2>nul
if not errorlevel 1 (set "PY=py -3" & exit /b 0)
python --version >nul 2>nul
if not errorlevel 1 (set "PY=python" & exit /b 0)
exit /b 0

:nowinget
echo winget is not available. Install Python from the opened page (tick 'Add python.exe to PATH') and run this again.
start "" https://www.python.org/downloads/
pause
exit /b 1

:nopy
echo Python was installed but is not visible yet. Close this window and run start_windows.bat again.
pause
exit /b 1

:fail
echo Installation failed. Check your internet connection and try again.
pause
exit /b 1
