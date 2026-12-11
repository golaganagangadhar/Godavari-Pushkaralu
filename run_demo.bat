@echo off
cd /d "%~dp0"
title YatraVaani - Pilgrim Multilingual Voice Assistant
echo ===================================================
echo   Starting YatraVaani Hackathon Prototype Server
echo ===================================================
echo.
echo   Stopping any previous server on port 8000...
for /f "tokens=5" %%a in ('netstat -ano ^| findstr :8000 ^| findstr LISTENING') do (
    taskkill /PID %%a /F >nul 2>nul
)
taskkill /IM cloudflared.exe /F >nul 2>nul

echo   ALL-IN-ONE DEMO FRAME: http://localhost:8000/demo
echo   Pilgrim QR Voice App : http://localhost:8000/?loc=ghat_gate_2
echo   Helpdesk ^& Admin UI  : http://localhost:8000/dashboard
echo   WhatsApp ^& IVR Sim   : http://localhost:8000/channels
echo   Printable A4 Poster  : http://localhost:8000/poster
echo.
echo   Opening all 3 sites together in ONE browser tab...
echo.

start "" cmd /c "timeout /t 2 /nobreak >nul && start http://localhost:8000/demo"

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

echo Python 3 not found. Please install Python 3 or add it to PATH.
pause
