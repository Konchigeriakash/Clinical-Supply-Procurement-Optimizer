@echo off
setlocal EnableExtensions EnableDelayedExpansion
cd /d "%~dp0"

set "PY_CMD="

REM 1. Prefer project-local virtual environment if present
if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
  if !errorlevel! equ 0 set "PY_CMD=.venv\Scripts\python.exe"
)

REM 2. Try python on PATH (rejects Microsoft Store WindowsApps stub and Python < 3.11)
if not defined PY_CMD (
  for /f "delims=" %%P in ('where python 2^>nul') do (
    if not defined PY_CMD (
      "%%P" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
      if !errorlevel! equ 0 set "PY_CMD=%%P"
    )
  )
)

REM 3. Try Python Launcher (py -3)
if not defined PY_CMD (
  where py >nul 2>nul
  if !errorlevel! equ 0 (
    py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
    if !errorlevel! equ 0 set "PY_CMD=py -3"
  )
)

REM 4. Probe common Windows Python 3.11+ installation directories
if not defined PY_CMD (
  for %%D in ("%LOCALAPPDATA%\Programs\Python\Python313" "%LOCALAPPDATA%\Programs\Python\Python312" "%LOCALAPPDATA%\Programs\Python\Python311" "C:\Python313" "C:\Python312" "C:\Python311" "C:\Program Files\Python313" "C:\Program Files\Python312" "C:\Program Files\Python311") do (
    if not defined PY_CMD if exist "%%~D\python.exe" (
      "%%~D\python.exe" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>nul
      if !errorlevel! equ 0 set "PY_CMD=%%~D\python.exe"
    )
  )
)

if not defined PY_CMD (
  echo.
  echo [ERROR] No working Python 3.11+ installation was found.
  echo Note: The Windows "WindowsApps\python.exe" alias is a Microsoft Store stub, not Python.
  echo.
  echo Install Python 3.11+ from https://www.python.org/downloads/ ^(check "Add python.exe to PATH"^)
  echo or run in PowerShell:
  echo   winget install -e --id Python.Python.3.12
  echo.
  pause
  exit /b 1
)

REM 5. Ensure cocytus and required dependencies are importable
call :run_py -c "import fastapi, uvicorn, scipy, pandas, pydantic, reportlab, numpy, cocytus" >nul 2>nul
if %errorlevel% neq 0 (
  echo Installing Cocytus and dependencies into local .venv...
  if not exist ".venv\Scripts\python.exe" (
    call :run_py -m venv .venv
    if !errorlevel! neq 0 (
      echo.
      echo [ERROR] Failed to create .venv virtual environment.
      pause
      exit /b 1
    )
  )
  set "PY_CMD=.venv\Scripts\python.exe"
  ".venv\Scripts\python.exe" -m pip install -r requirements.lock
  if !errorlevel! equ 0 ".venv\Scripts\python.exe" -m pip install --no-deps --no-build-isolation -e .
  if !errorlevel! neq 0 (
    echo.
    echo [ERROR] Failed to install package dependencies. Check your network/pip setup.
    pause
    exit /b 1
  )
)

echo Starting Cocytus at http://127.0.0.1:8000/
echo SIMULATED, nothing is sent to suppliers
call :run_py -m cocytus.api --host 127.0.0.1 --port 8000 --open
set "EXIT_CODE=%errorlevel%"
if %EXIT_CODE% neq 0 (
  echo.
  echo [ERROR] Server exited with code %EXIT_CODE%.
  pause
  exit /b %EXIT_CODE%
)
exit /b 0

:run_py
if "%PY_CMD%"=="py -3" (
  py -3 %*
) else (
  "%PY_CMD%" %*
)
exit /b %errorlevel%
