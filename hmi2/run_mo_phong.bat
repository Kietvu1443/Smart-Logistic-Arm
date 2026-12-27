@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PY=%~dp0..\.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=%~dp0..\..\Kilo-Arm\.venv\Scripts\python.exe"
"%PY%" ..\tests\hmi2_demo_flow.py
pause
