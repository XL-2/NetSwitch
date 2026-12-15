@echo off
net session >nul 2>&1
if %errorlevel% neq 0 (
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
powershell -NoProfile -Command "Set-NetIPInterface -InterfaceIndex 19 -InterfaceMetric 10; Set-NetIPInterface -InterfaceIndex 20 -InterfaceMetric 50"
echo.
echo  [OK] GAME MODE: LAN (wired) priority, WLAN standby.
echo.
timeout /t 3 >nul
