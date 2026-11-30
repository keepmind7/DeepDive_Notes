@echo off
chcp 65001 > nul
set PYTHONUTF8=1
cd /d "%~dp0"
echo DeepDive Notes: http://127.0.0.1:8799
start "" http://127.0.0.1:8799
py -m uvicorn app.main:app --host 127.0.0.1 --port 8799
