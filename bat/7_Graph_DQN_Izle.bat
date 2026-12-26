@echo off
setlocal
cd /d "%~dp0.."
set "PY_CMD=python"
if exist ".venv\Scripts\python.exe" set "PY_CMD=.venv\Scripts\python.exe"
echo Cologne-3 - Graph + DQN
echo SUMO-GUI penceresinde Play tusuna basin.
echo Konsol, komsu bilgisiyle degisen faz kararlarini gosterir.
"%PY_CMD%" src\corridor3_runner.py graph --duration 1800
pause
