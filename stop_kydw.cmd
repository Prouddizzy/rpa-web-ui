@echo off
setlocal

chcp 65001 >nul
set "WORKDIR=%~dp0"
set "WORKDIR=%WORKDIR:~0,-1%"

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$workdir = [System.IO.Path]::GetFullPath('%WORKDIR%');" ^
  "$edgeProfile = Join-Path $workdir 'data\browser_profiles\default';" ^
  "$targets = Get-CimInstance Win32_Process | Where-Object {" ^
  "  ($_.Name -in @('python.exe','pythonw.exe') -and $_.CommandLine -and $_.CommandLine -like ('*' + $workdir + '*') -and $_.CommandLine -like '*kydw.cli serve*') -or" ^
  "  ($_.Name -eq 'msedge.exe' -and $_.CommandLine -and $_.CommandLine -like '*--remote-debugging-port=9223*' -and $_.CommandLine -like ('*' + $edgeProfile + '*'))" ^
  "};" ^
  "if (-not $targets) { Write-Host 'No related kydwAuto processes found.'; exit 0 }" ^
  "foreach ($p in $targets) { Write-Host ('Stopping ' + $p.Name + ' PID=' + $p.ProcessId); Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }" ^
  "Write-Host 'Done.'"

endlocal
