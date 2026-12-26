@echo off
chcp 65001 >nul
cd /d "%~dp0"

:: Auto-elevate ONCE on the main desktop so child session apps launch with RunLevel=1 (no UAC error inside child desktop)
net session >nul 2>&1
if %errorlevel% neq 0 (
    echo Requesting Administrator privileges on main desktop...
    powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath '%~f0' -ArgumentList '%*' -Verb RunAs"
    exit /b
)

echo Launching OK-SP Child Session Workspace (GUI + Silver Palace)...
".venv\Scripts\python.exe" "src\dev_child_workspace.py" %*
if %errorlevel% neq 0 pause
