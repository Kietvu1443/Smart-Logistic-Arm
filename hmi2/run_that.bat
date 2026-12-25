@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo CHE DO THAT: bang tai va tay may se chay sau khi ban mo khoa tren trang.
..\.venv\Scripts\python.exe server.py --cho-phep-that
pause
