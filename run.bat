@echo off
chcp 65001 > nul
set PYTHONUTF8=1
cd /d "%~dp0"
rem If the server is already running, only open the browser (a second server must not touch the first one's jobs)
curl -s -o nul -m 2 http://127.0.0.1:8799/api/settings >nul 2>&1
if %errorlevel%==0 (
  echo DeepDive Notes is already running. Opening the browser.
  start "" http://127.0.0.1:8799
  timeout /t 3 >nul
  exit /b
)
echo DeepDive Notes: http://127.0.0.1:8799
start "" http://127.0.0.1:8799
py -m uvicorn app.main:app --host 127.0.0.1 --port 8799
