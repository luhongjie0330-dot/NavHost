@echo off
setlocal
set "APP_DIR=%~dp0"
set "PY="
if exist "%APP_DIR%.venv\Scripts\pythonw.exe" set "PY=%APP_DIR%.venv\Scripts\pythonw.exe"
if not defined PY if exist "%APP_DIR%..\.devtools\venv\Scripts\pythonw.exe" set "PY=%APP_DIR%..\.devtools\venv\Scripts\pythonw.exe"
if not defined PY (
  where pythonw >nul 2>nul
  if not errorlevel 1 set "PY=pythonw"
)
if not defined PY (
  echo [NavHost] Python not found. Install Python 3.10+ and run: pip install -r requirements.txt
  pause
  exit /b 1
)
start "" "%PY%" "%APP_DIR%main.py"
endlocal
