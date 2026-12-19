@echo off
cd /d "%~dp0"
title SOS-Link Exhibition Launcher

echo ========================================================
echo   SOS-LINK :: OFFLINE DISASTER RELIEF MISSION CONTROL
echo ========================================================
echo [Pre-Flight 1/3] Local LLM (LM Studio) running on port 1234
echo [Pre-Flight 2/3] Laptop Wi-Fi connected to EMERGENCY-SOS-HUB (192.168.4.50)
echo [Pre-Flight 3/3] Arduino Nano Hardware Beacon plugged into COM8
echo ========================================================
echo.
echo Opening Mission Control in 3 seconds...
start "" cmd /c "timeout /t 3 /nobreak >nul && start http://127.0.0.1/command"

.\venv\Scripts\uvicorn.exe server:app --host 0.0.0.0 --port 80

echo.
echo [SOS-Link] Server stopped.
pause
