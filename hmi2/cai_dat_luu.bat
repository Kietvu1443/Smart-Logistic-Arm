@echo off
chcp 65001 >nul
cd /d "%~dp0"
..\.venv\Scripts\python.exe cai_dat_bo_mach.py luu
pause
