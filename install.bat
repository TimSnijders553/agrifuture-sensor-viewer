 @echo off
cd /d "%~dp0"
echo Setting up the Arduino Sensor Viewer...
py -m pip install -r requirements.txt
if errorlevel 1 (
  echo.
  echo Setup did not finish. Install Python 3 from python.org, then run this file again.
  pause
  exit /b 1
)
echo.
echo Setup complete. Double-click START.bat whenever you want to use the viewer.
pause
