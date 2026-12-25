@echo off
chcp 65001 >nul
cd /d "%~dp0"
..\.venv\Scripts\python.exe ..\tests\hmi2_demo_flow.py
pause
