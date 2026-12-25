@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Starting OK-SP Dev Agent Daemon (Hot-Reload + F8 Emergency Stop)...
".venv\Scripts\python.exe" "src\dev_agent_daemon.py"
pause
