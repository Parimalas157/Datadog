@echo off
setlocal
cd /d "%~dp0"

REM Pick Python launcher (prefer 3.12 if available, then python, then py -3)
where py >nul 2>nul
if %errorlevel%==0 (
    py -3.12 -c "import sys" >nul 2>nul
    if %errorlevel%==0 (
        set "PY=py -3.12"
    )
)
if "%PY%"=="" (
    where python >nul 2>nul
    if %errorlevel%==0 (
        set "PY=python"
    ) else (
        where py >nul 2>nul
        if %errorlevel%==0 (
            set "PY=py -3"
        ) else (
            echo [ERROR] Python 3.10+ not found. Install from https://www.python.org/downloads/ and tick "Add to PATH".
            pause
            exit /b 1
        )
    )
)

if not exist ".venv\Scripts\python.exe" (
    echo Creating virtual environment in .venv ...
    %PY% -m venv .venv
    if errorlevel 1 (
        echo [ERROR] Failed to create virtual environment.
        pause
        exit /b 1
    )
)

set "VENV_PY=.venv\Scripts\python.exe"
echo Installing/checking dependencies ...
"%VENV_PY%" -m pip install --disable-pip-version-check -r backend\requirements.txt
if errorlevel 1 (
    echo [ERROR] Dependency installation failed.
    pause
    exit /b 1
)

if not exist ".env" if exist ".env.example" (
    echo Tip: copy .env.example to .env to customize port, DB path, or Datadog keys.
)

if "%PORT%"=="" set "PORT=8000"
if "%HOST%"=="" set "HOST=127.0.0.1"

echo.
echo Starting IncidentOps at http://%HOST%:%PORT%
echo Interactive API docs:   http://%HOST%:%PORT%/docs
echo Press Ctrl+C to stop.
echo.
"%VENV_PY%" -m uvicorn backend.main:app --host %HOST% --port %PORT%
