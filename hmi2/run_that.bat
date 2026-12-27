@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PY=%~dp0..\.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=%~dp0..\..\Kilo-Arm\.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo THẤT BẠI: không thấy môi trường Python .venv. Xem HUONG_DAN.md.
  pause
  exit /b 1
)
echo CHE DO THAT: bang tai va tay may se chay sau khi ban mo khoa tren trang.
"%PY%" server.py --cho-phep-that
pause
