@echo off
setlocal EnableExtensions

cd /d "%~dp0"
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
set PYTHONPATH=%~dp0src

echo kydwAuto launcher
echo.
echo Console:
echo   http://127.0.0.1:8787/
echo   http://%COMPUTERNAME%:8787/
echo.
echo Close this window to stop the web service process.
echo Use stop_kydw.cmd to stop the web service and the project Edge CDP window.
echo.

E:\_college\soft\pythonsoft\python.exe -m kydw.cli serve

echo.
echo kydwAuto exited.
pause
endlocal
