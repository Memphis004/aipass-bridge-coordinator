@echo off
rem Start AiPASS Bridge Coordinator (loop mode) — double-click to run
rem Prepend tool dirs to PATH so bare python/bun/bunx also work in child processes
rem (the old bare-"python" worker_command failed: 'python' is not recognized)
set "PATH=%LOCALAPPDATA%\Programs\Python\Python312;%USERPROFILE%\.bun\bin;%PATH%"
cd /d "%~dp0"
python scripts\ai_bridge_coordinator.py --loop
pause