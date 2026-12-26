@echo off
chcp 65001 > nul
set PYTHONUTF8=1
cd /d "%~dp0"
rem One quick Python run: check the version and packages, then remember where this app is so the plugin can find your notes
py -c "import os,pathlib,sys,importlib.util as u; sys.version_info<(3,11) and sys.exit(100); n=[m for m in 'fastapi uvicorn imageio_ffmpeg trafilatura pypdf yt_dlp'.split() if not u.find_spec(m)]; n and sys.exit(print(*n) or 4); (pathlib.Path.home()/'.deepdive-notes').write_text(os.getcwd(),'utf-8')"
if errorlevel 100 goto nopython
if errorlevel 4 goto nopackage
rem If the server is already running, only open the browser (a second server must not touch the first one's jobs)
curl -s -o nul -m 2 http://127.0.0.1:8799/api/settings >nul 2>&1
if %errorlevel%==0 (
  echo DeepDive Notes is already running. Opening the browser.
  start "" "http://127.0.0.1:8799/?%RANDOM%"
  timeout /t 3 >nul
  exit /b
)
echo DeepDive Notes: http://127.0.0.1:8799
start "" "http://127.0.0.1:8799/?%RANDOM%"
py -m uvicorn app.main:app --host 127.0.0.1 --port 8799
rem Keep the window open when the server stops with an error, so the reason can be read
if errorlevel 1 pause
exit /b

:nopython
echo.
echo  Python 3.11 이상이 없어서 앱을 켤 수 없습니다.
echo.
echo  1. https://www.python.org/downloads/ 에서 Python을 받아 설치합니다.
echo  2. run.bat을 다시 더블클릭합니다.
echo.
echo  아무 키나 누르면 이 창이 닫힙니다.
pause >nul
exit /b 1

:nopackage
echo.
echo  위에 적힌 패키지가 없어서 앱을 켤 수 없습니다.
echo.
echo  1. PowerShell을 열고 아래 명령을 붙여 넣어 설치합니다. 몇 분 걸립니다.
echo.
echo     py -m pip install --user -r "%~dp0requirements.txt"
echo.
echo  2. run.bat을 다시 더블클릭합니다.
echo.
echo  아무 키나 누르면 이 창이 닫힙니다.
pause >nul
exit /b 1
