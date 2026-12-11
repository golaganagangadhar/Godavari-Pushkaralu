@echo off
cd /d "%~dp0"
title YatraVaani - Offline Local Ghat Wi-Fi Node (Zero Internet Needed)
echo ===============================================================
echo   YatraVaani - OFFLINE LOCAL GATE WI-FI NODE MODE
echo   Works with ZERO Mobile Internet / ZERO Cellular Signal
echo ===============================================================
echo.
echo   1. Turn ON Windows Mobile Hotspot (or connect laptop + phones to same local router)
echo   2. Keep this window open
echo   3. Open QR Poster: http://localhost:8000/poster?offline=1
echo   4. Any phone on that Wi-Fi can scan the QR with ZERO SIM data!
echo.
echo   Stopping any previous server on port 8000...
for /f "tokens=5" %%a in ('netstat -ano ^| findstr :8000 ^| findstr LISTENING') do (
    taskkill /PID %%a /F >nul 2>nul
)
taskkill /IM cloudflared.exe /F >nul 2>nul

set YATRA_NO_TUNNEL=1
set YATRA_OFFLINE_MODE=1

start "" cmd /c "timeout /t 2 /nobreak >nul && start http://localhost:8000/poster?offline=1 && start http://localhost:8000/demo"

if exist "C:\Users\Gangadhar\.platformio\penv\Scripts\python.exe" (
    "C:\Users\Gangadhar\.platformio\penv\Scripts\python.exe" backend\fastapi_app.py
    pause
    goto :eof
)

python --version >nul 2>nul
if %errorlevel%==0 (
    python backend\fastapi_app.py
    pause
    goto :eof
)

echo Python 3 not found.
pause
