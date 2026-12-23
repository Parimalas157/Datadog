@echo off
setlocal
cd /d "%~dp0"

set "PY="
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
if "%PY%"=="" (
    py -3.12 -c "import sys" >nul 2>nul && set "PY=py -3.12"
)
if "%PY%"=="" (
    where python >nul 2>nul && set "PY=python" || set "PY=py -3"
)

if "%MOCK_SCENARIO%"=="" set "MOCK_SCENARIO=bad_deploy"
echo Starting Mock Datadog API (scenario: %MOCK_SCENARIO%) on http://127.0.0.1:9000
echo In another terminal, set DD_BASE=http://127.0.0.1:9000 DD_API_KEY=demo DD_APP_KEY=demo and run run.bat
%PY% -m uvicorn tests.mock_datadog:app --host 127.0.0.1 --port 9000
