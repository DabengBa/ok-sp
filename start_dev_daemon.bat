@echo off
chcp 65001 >nul
net session >nul 2>&1
if %errorLevel% neq 0 (
    echo Requesting Administrator privileges so the daemon can send inputs to the elevated game window...
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)
cd /d "%~dp0"
echo Starting OK-SP Dev Agent Daemon (Admin + Hot-Reload + F8 Emergency Stop)...
".venv\Scripts\python.exe" "src\dev_agent_daemon.py"
pause
