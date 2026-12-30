@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not defined PIO set "PIO=%USERPROFILE%\.platformio\penv\Scripts\pio.exe"
if not exist "%PIO%" (
  echo THẤT BẠI: không thấy PlatformIO tại "%PIO%". Cài PlatformIO trong VS Code trước.
  pause
  exit /b 1
)
echo TẮT CÔNG TẮC V+ CỦA SERVO và ngắt kết nối trong HMI trước khi nạp.
set "OK="
set /p "OK=Gõ C rồi Enter nếu V+ đã tắt: "
if /i not "%OK%"=="C" (
  echo Đã hủy, chưa nạp gì.
  pause
  exit /b 1
)
set "PYTHONIOENCODING=utf-8"
call "%PIO%" run -d firmware -t upload
if errorlevel 1 (
  echo.
  echo THẤT BẠI. Cổng bận: đóng HMI và Serial Monitor. Đứng ở "Connecting...": giữ BOOT, bấm RESET, thả BOOT.
  pause
  exit /b 1
)
echo.
echo NẠP THÀNH CÔNG. Mở HMI và kết nối lại trước khi bật V+.
pause
