@echo off
setlocal
cd /d "%~dp0.."
set "PY_CMD=python"
if exist ".venv\Scripts\python.exe" set "PY_CMD=.venv\Scripts\python.exe"
echo Cologne-3 - Graph-DQN (10 girdi, 50 bolum)
echo SUMO-GUI penceresinde Play tusuna basin.
"%PY_CMD%" src\corridor3_runner.py graph-dqn --duration 1800
pause
